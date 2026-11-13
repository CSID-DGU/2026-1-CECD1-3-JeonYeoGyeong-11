/* The kiosk program: start → 매장/포장 → menu and cart → points (optional) → pay at the reader →
   order number. Talks to /kiosk/{seller}/api/... with the kiosk cookie's CSRF token; the device
   (reader, printer, sounds) is window.device from device.js. */
(function () {
  var K = window.KIOSK; if (!K || !K.enabled) return;
  var $ = function (id) { return document.getElementById(id); };
  var dev = window.device || null;
  var base = '/kiosk/' + K.seller + '/api/orders';
  var won = function (n) { return (n || 0).toLocaleString('ko-KR') + '원'; };
  var esc = function (s) { var d = document.createElement('div'); d.textContent = s == null ? '' : s; return d.innerHTML; };
  var photo = function (name) { return name ? '/media/' + K.seller + '/' + name : null; };
  var img = function (name, cls) { return name ? '<img src="' + photo(name) + '" alt="">' : '<span class="ph">' + '</span>'; };
  var order = null, rec = null, kind = 'dine_in', view = 'start', busy = false, lastTouch = Date.now(), idleTimer = null, countTimer = null;

  function toast(msg, bad) { var t = $('k-toast'); t.textContent = msg; t.className = 'k-toast' + (bad ? ' bad' : ''); t.hidden = false; clearTimeout(toast._t); toast._t = setTimeout(function () { t.hidden = true; }, 2400); }
  function api(path, body, method) {
    if (busy) return Promise.resolve(null);
    busy = true;
    return fetch(base + path, {method: method || 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': K.csrf},
      body: method === 'GET' ? undefined : JSON.stringify(body || {})})
      .then(function (r) { return r.json(); })
      .then(function (j) { busy = false; if (j.error) { toast(j.error, true); return null; } if (j.order) { order = j.order; rec = j.recommend; } return j; })
      .catch(function () { busy = false; toast('연결이 끊겼습니다. 직원을 불러 주세요.', true); return null; });
  }
  function show(name) {
    view = name;
    ['start', 'kind', 'menu', 'points', 'pay', 'done'].forEach(function (v) { $('v-' + v).hidden = v !== name; });
    $('sheet-item').hidden = true; $('sheet-cart').hidden = true;
    lastTouch = Date.now();
  }

  // ── start board: the store's popular menus with photos ─────────────────────
  (function () {
    var ids = Object.keys(K.items).filter(function (i) { return K.items[i].photo && !K.items[i].sold_out; }).slice(0, 3);
    $('start-board').innerHTML = ids.map(function (i) { var m = K.items[i]; return '<figure>' + img(m.photo) + '<figcaption><span>' + esc(m.title) + '</span><span>' + won(m.price) + '</span></figcaption></figure>'; }).join('');
  })();
  $('v-start').addEventListener('click', function () { show('kind'); });
  document.querySelectorAll('[data-go]').forEach(function (b) {
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      var go = b.dataset.go;
      if (go === 'restart') restart(); else if (go === 'start') show('start'); else if (go === 'menu') show('menu');
    });
  });
  document.querySelectorAll('[data-kind]').forEach(function (b) {
    b.addEventListener('click', function () {
      kind = b.dataset.kind;
      api('', {kind: kind}).then(function (j) { if (!j) return; $('kind-label').textContent = kind === 'takeout' ? '포장' : '매장'; render(); show('menu'); });
    });
  });
  function restart() {
    clearInterval(countTimer);
    if (order && order.status === 'open') api('/' + order.ticket_id + '/cancel', {});
    order = null; rec = null; digits = '010'; showPhone(); $('k-member-box').innerHTML = '';
    show('start');
  }

  // ── menu ────────────────────────────────────────────────────────────────────
  var section = '';
  $('k-rail').querySelectorAll('[data-section]').forEach(function (b) {
    b.addEventListener('click', function () {
      section = b.dataset.section; $('k-rail').querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', x === b); });
      document.querySelectorAll('.k-card').forEach(function (c) { c.hidden = !!section && c.dataset.section !== section; });
      $('k-list').scrollTop = 0;
    });
  });
  document.querySelectorAll('.k-card').forEach(function (c) { c.addEventListener('click', function () { openItem(c.dataset.id); }); });
  var sheetQty = 1;
  function openItem(id) {
    var m = K.items[id]; if (!m || m.sold_out) return;
    sheetQty = 1;
    var groups = m.options || [], picks = {};
    groups.forEach(function (g) {
      var d = g.choices.filter(function (c) { return c.default; })[0];
      picks[g.name] = g.kind === 'single' ? (d ? [d.label] : []) : [];
    });
    function unit() {
      var sum = m.price;
      groups.forEach(function (g) { g.choices.forEach(function (c) { if (picks[g.name].indexOf(c.label) >= 0) sum += c.delta; }); });
      return sum;
    }
    function groupHtml(g, gi) {
      return '<div class="k-opt"><div class="k-opt-h"><b>' + esc(g.name) + '</b><span>' + (g.kind === 'single' ? (g.required ? '하나 선택' : '하나 선택 · 선택사항') : '여러 개 선택 가능') + '</span></div><div class="k-chips">' +
        g.choices.map(function (c) {
          var on = picks[g.name].indexOf(c.label) >= 0;
          return '<button type="button" class="' + (on ? 'active' : '') + '" data-g="' + gi + '" data-c="' + esc(c.label) + '">' + esc(c.label) + (c.delta ? '<small>+' + c.delta.toLocaleString('ko-KR') + '</small>' : '') + '</button>';
        }).join('') + '</div></div>';
    }
    var body = $('sheet-item-body');
    body.innerHTML = '<div class="k-hero">' + img(m.photo) + '<div><h3>' + esc(m.title) + '</h3><p>' + esc(m.description || '') + '</p><div class="k-price">' + won(m.price) + '</div></div></div>' +
      groups.map(groupHtml).join('') +
      '<div class="k-qty"><button type="button" data-q="-1">−</button><b id="sheet-q">1</b><button type="button" data-q="1">＋</button></div>' +
      '<div class="actions"><button type="button" class="kbtn light" id="sheet-close">닫기</button><button type="button" class="kbtn" id="sheet-add">담기 · ' + won(m.price) + '</button></div>';
    function refresh() { $('sheet-q').textContent = sheetQty; $('sheet-add').textContent = '담기 · ' + won(unit() * sheetQty); }
    body.querySelectorAll('[data-q]').forEach(function (b) { b.onclick = function () { sheetQty = Math.max(1, Math.min(20, sheetQty + Number(b.dataset.q))); refresh(); }; });
    body.querySelectorAll('[data-g]').forEach(function (b) {
      b.onclick = function () {
        var g = groups[Number(b.dataset.g)], label = b.dataset.c, cur = picks[g.name];
        if (g.kind === 'single') { picks[g.name] = (cur[0] === label && !g.required) ? [] : [label]; }
        else { var i = cur.indexOf(label); if (i >= 0) cur.splice(i, 1); else cur.push(label); }
        b.parentNode.querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', picks[g.name].indexOf(x.dataset.c) >= 0); });
        refresh();
      };
    });
    $('sheet-close').onclick = function () { $('sheet-item').hidden = true; };
    $('sheet-add').onclick = function () {
      api('/' + order.ticket_id + '/lines', {item_id: id, quantity: sheetQty, options: picks}).then(function (j) { if (j) { $('sheet-item').hidden = true; render(); toast(m.title + ' ' + sheetQty + '개를 담았습니다'); } });
    };
    $('sheet-item').hidden = false;
  }
  $('sheet-item').addEventListener('click', function (e) { if (e.target === this) this.hidden = true; });
  $('sheet-cart').addEventListener('click', function (e) { if (e.target === this) this.hidden = true; });

  function lines() { return order ? order.lines.filter(function (l) { return !l.voided_at; }) : []; }
  function render() {
    if (!order) return;
    var ls = lines(), n = ls.reduce(function (a, l) { return a + l.quantity; }, 0);
    $('k-sum').innerHTML = '<span>담은 메뉴 ' + n + '개' + (n ? ' · 눌러서 보기' : '') + '</span><b>' + won(order.total) + '</b>';
    $('k-checkout').disabled = !n;
    renderRec();
  }
  function renderRec() {
    var box = $('k-rec'); if (!rec) { box.hidden = true; return; }
    var list = rec.cart || [];
    var title = {model: '함께 고르면 좋은 메뉴', together: '같이 주문 많이 합니다'}[rec.cart_mode] || '지금 많이 찾는 메뉴';
    var sub = {model: 'AI 예측과 주문 기록을 함께 보여 드립니다', together: '담은 메뉴와 함께 나간 조합'}[rec.cart_mode] || '최근 30일 판매 순';
    if (!list.length) { box.hidden = true; return; }
    box.hidden = false;
    box.innerHTML = '<div class="k-rec-h"><b>' + title + '</b><span>' + sub + '</span></div><div class="k-rec-row">' + list.slice(0, 4).map(function (m) {
      return '<button type="button" class="k-rec-item" data-id="' + m.item_id + '">' + img(m.photo) + '<span><span class="n">' + esc(m.title) + '</span><span class="p">' + won(m.price) + '</span>' +
        (m.people ? '<span class="m">AI 예측</span>' : m.with_title ? '<span class="m">' + esc(m.with_title) + '와 ' + m.times + '번</span>' : rec.cart_mode === 'model' ? '<span class="m">인기 메뉴</span>' : '') + '</span></button>';
    }).join('') + '</div>';
    box.querySelectorAll('[data-id]').forEach(function (b) { b.onclick = function () { openItem(b.dataset.id); }; });
  }
  $('k-sum').addEventListener('click', openCart);
  function openCart() {
    var ls = lines(); if (!ls.length) return;
    var body = $('sheet-cart-body');
    body.innerHTML = '<h3>담은 메뉴</h3><ul class="k-lines">' + ls.map(function (l) {
      var m = K.items[l.item_id_local] || {};
      return '<li>' + img(m.photo) + '<div><div class="n">' + esc(l.title) + '</div>' + (l.memo ? '<div class="memo">' + esc(l.memo) + '</div>' : '') + '<div class="s">' + won(l.unit_price) + '</div></div>' +
        '<div class="q"><button type="button" data-line="' + l.line_id + '" data-q="-1">−</button><b>' + l.quantity + '</b><button type="button" data-line="' + l.line_id + '" data-q="1">＋</button></div><div class="t">' + won(l.total) + '</div></li>';
    }).join('') + '</ul><div class="k-total"><span>합계</span><b>' + won(order.total) + '</b></div>' +
      '<div class="actions"><button type="button" class="kbtn light" id="cart-more">더 담기</button><button type="button" class="kbtn" id="cart-go">주문하기</button></div>';
    body.querySelectorAll('[data-line]').forEach(function (b) {
      b.onclick = function () {
        var l = lines().find(function (x) { return x.line_id === b.dataset.line; }); if (!l) return;
        api('/' + order.ticket_id + '/lines/' + l.line_id, {quantity: l.quantity + Number(b.dataset.q)}).then(function (j) { if (!j) return; render(); if (lines().length) openCart(); else $('sheet-cart').hidden = true; });
      };
    });
    $('cart-more').onclick = function () { $('sheet-cart').hidden = true; };
    $('cart-go').onclick = function () { $('sheet-cart').hidden = true; show('points'); pointsView(); };
    $('sheet-cart').hidden = false;
  }
  $('k-checkout').addEventListener('click', function () { show('points'); pointsView(); });

  // ── points ──────────────────────────────────────────────────────────────────
  var digits = '010';
  function showPhone() { var d = digits; $('k-phone').textContent = d.slice(0, 3) + (d.length > 3 ? '-' + d.slice(3, 7) : '-') + (d.length > 7 ? '-' + d.slice(7, 11) : ''); }
  $('k-pad').querySelectorAll('button').forEach(function (b) {
    b.onclick = function () { var k = b.dataset.k; if (k === '지움') digits = '010'; else if (k === '⌫') digits = digits.length > 3 ? digits.slice(0, -1) : digits; else if (digits.length < 11) digits += k; showPhone(); };
  });
  function pointsView() {  // a fresh entry: keypad up, nothing attached yet
    digits = '010'; showPhone();
    $('v-points').classList.remove('found'); $('k-member-box').innerHTML = '';
    $('k-points-q').textContent = '포인트 적립하시겠습니까?';
    $('k-points-ok').textContent = '적립하고 결제';
    $('k-points-ok').onclick = attach;
  }
  function attach() {
    if (digits.length < 10) { toast('번호를 끝까지 눌러 주세요'); return; }
    api('/' + order.ticket_id + '/member', {phone: digits}).then(function (j) {
      if (!j) return;
      var fresh = !!j.member_new;
      $('v-points').classList.add('found');  // the keypad goes away and the picks take its place, so the view stays inside the screen
      $('k-points-q').textContent = fresh ? '처음 오셨습니다' : '다시 오셨습니다';
      memberView(fresh, j.consent);
      $('k-points-ok').textContent = '결제하러 가기';
      $('k-points-ok').onclick = function () { show('pay'); payView(); };
    });
  }
  function memberView(fresh, consent) {
    var m = order.member, picks = (rec && rec.items) || [];
    var head = '<div class="k-found"><span>****-' + digits.slice(-4) + (fresh ? ' · 회원 등록' : ' · 지난 방문 ' + m.visits + '번') + '</span><span>' + (m.points || 0).toLocaleString('ko-KR') + 'P</span></div>';
    if (!consent) {  // asked once: nothing of this customer reaches the model before a yes
      $('k-member-box').innerHTML = head + '<div class="k-consent"><h3>맞춤 추천을 받으시겠습니까?</h3><p>동의하면 이 가게에서 주문한 내역으로 추천 모델이 배웁니다. 기록은 가게 안에만 있고 전화번호는 저장하지 않습니다. 동의하지 않아도 적립은 됩니다.</p>' +
        '<div class="k-consent-btns"><button type="button" class="kbtn light" id="consent-no">적립만</button><button type="button" class="kbtn" id="consent-yes">동의</button></div></div>';
      $('consent-yes').onclick = function () { api('/' + order.ticket_id + '/consent', {agree: true}).then(function (r) { if (r) memberView(fresh, true); }); };
      $('consent-no').onclick = function () { api('/' + order.ticket_id + '/consent', {agree: false}).then(function (r) { if (r) { $('k-member-box').innerHTML = head + '<p class="k-note">적립만 합니다. 주문 내역은 회원 기록으로 학습하지 않습니다.</p>'; } }); };
      return;
    }
    $('k-member-box').innerHTML = head +
      (picks.length ? '<div class="k-ai"><h3>이것도 어떠세요?</h3><p>' + (fresh ? '처음이라 이 가게에서 많이 나가는 메뉴부터입니다. 다음부터 취향대로 바뀝니다.' : '지난 주문으로 고른 메뉴. 누르면 담깁니다.') + '</p><div class="k-rec-row">' + picks.slice(0, 4).map(function (p) {
        return '<button type="button" class="k-rec-item" data-add="' + p.item_id + '">' + img(p.photo) + '<span><span class="n">' + esc(p.title) + '</span><span class="p">' + won(p.price) + '</span>' + (!fresh && p.pop_rank > 5 ? '<span class="m">단골 취향</span>' : '') + '</span></button>';
      }).join('') + '</div></div>' : '');
    $('k-member-box').querySelectorAll('[data-add]').forEach(function (b) { b.onclick = function () { api('/' + order.ticket_id + '/lines', {item_id: b.dataset.add}).then(function (r) { if (r) { render(); toast('담았습니다 · ' + won(order.total)); } }); }; });
  }
  pointsView();
  $('k-points-skip').onclick = function () {  // a number typed by mistake must not earn points or teach the model
    if (!order.member) { show('pay'); payView(); return; }
    api('/' + order.ticket_id + '/member', {}).then(function (j) { if (j) { show('pay'); payView(); } });
  };

  // ── pay ──────────────────────────────────────────────────────────────────────
  function payView() {
    $('pay-choose').hidden = false; $('pay-wait').hidden = true; $('pay-fail').hidden = true;
    $('pay-amount').textContent = won(order.total); $('pay-amount2').textContent = won(order.total);
  }
  document.querySelectorAll('[data-method]').forEach(function (b) {
    b.addEventListener('click', function () {
      var method = b.dataset.method, fail = $('k-fail').checked;
      $('pay-choose').hidden = true; $('pay-wait').hidden = false; $('pay-fail').hidden = true;
      $('pay-msg').textContent = method === 'easy' ? '아래 리더기에 휴대폰을 대 주세요' : '아래 리더기에 카드를 꽂아 주세요';
      var p = dev ? dev.cardPay({method: method, fail: fail}) : Promise.resolve({});
      p.then(function () {
        $('pay-msg').textContent = '승인됐습니다';
        return api('/' + order.ticket_id + '/pay', {method: method}).then(function (j) {
          if (!j || !j.paid) { payView(); return; }
          done(j.call_no);
        });
      }, function () { $('pay-choose').hidden = false; $('pay-wait').hidden = true; $('pay-fail').hidden = false; $('k-fail').checked = false; });
    });
  });
  function done(no) {
    show('done');
    $('done-no').textContent = no || '-';
    $('done-sub').textContent = (kind === 'takeout' ? '포장' : '매장') + ' · ' + won(order.total) + (order.member ? ' · 적립 ' + (order.points_earned || 0) + 'P' : '');
    if (dev) {
      var ls = lines();
      dev.print('<div class="receipt" style="padding:10px 8px;font-size:9px;gap:5px"><header><h1 style="font-size:11px">' + esc(K.store) + '</h1><p>주문표 · ' + (kind === 'takeout' ? '포장' : '매장') + '</p></header>' +
        '<div style="text-align:center;font:800 26px/1.1 var(--font)">' + esc(String(no || '-')) + '</div>' +
        '<table class="rc-lines">' + ls.map(function (l) { return '<tr><td>' + esc(l.title) + (l.memo ? '<br><small>' + esc(l.memo) + '</small>' : '') + '</td><td class="num">' + l.quantity + '</td></tr>'; }).join('') + '</table>' +
        '<dl class="rc-sum"><dt>합계</dt><dd>' + won(order.total) + '</dd></dl></div>', {height: Math.min(170, 90 + ls.length * 12)});
    }
    var left = 10; clearInterval(countTimer);
    countTimer = setInterval(function () { left -= 1; $('done-count').textContent = left + '초 뒤 처음 화면으로 돌아갑니다'; if (left <= 0) { clearInterval(countTimer); order = null; restart(); } }, 1000);
  }

  // ── idle: walk away and the order is dropped ────────────────────────────────
  document.addEventListener('pointerdown', function () { lastTouch = Date.now(); if (!$('k-idle').hidden) return; });
  $('idle-stay').onclick = function () { $('k-idle').hidden = true; lastTouch = Date.now(); clearInterval(idleTimer); };
  setInterval(function () {
    if (view === 'start' || view === 'done' || !$('k-idle').hidden) return;
    if (Date.now() - lastTouch > 60000) {
      $('k-idle').hidden = false; var left = 15; $('idle-count').textContent = left + '초 뒤 처음 화면으로 돌아갑니다';
      clearInterval(idleTimer);
      idleTimer = setInterval(function () { left -= 1; $('idle-count').textContent = left + '초 뒤 처음 화면으로 돌아갑니다'; if (left <= 0) { clearInterval(idleTimer); $('k-idle').hidden = true; restart(); } }, 1000);
    }
  }, 5000);
  if (dev) dev.onReaderTap = function () { if (view !== 'pay') toast('주문을 담고 결제 단계에서 카드를 꽂습니다'); };
  show('start');
})();
