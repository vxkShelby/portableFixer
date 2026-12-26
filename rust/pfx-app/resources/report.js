
(function () {
  // A link into a folded section (the technical record) opens it first.
  document.addEventListener('click', function (e) {
    var a = e.target.closest ? e.target.closest('a[href^="#"]') : null;
    var d = a && document.getElementById(a.getAttribute('href').slice(1));
    while (d) { if (d.tagName === 'DETAILS') d.open = true; d = d.parentElement; }
  });
  // Browsers without ::details-content would print collapsed output - open
  // every <details> for the printout and restore the user's state afterwards.
  var reopened = [];
  window.addEventListener('beforeprint', function () {
    reopened = Array.prototype.slice.call(document.querySelectorAll('details:not([open])'));
    reopened.forEach(function (d) { d.open = true; });
  });
  window.addEventListener('afterprint', function () {
    reopened.forEach(function (d) { d.open = false; });
    reopened = [];
  });
  var bar = document.getElementById('pf-toolbar');
  if (!bar) return;
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card[data-status]'));
  var buttons = Array.prototype.slice.call(bar.querySelectorAll('button[data-filter]'));
  var search = document.getElementById('pf-search');
  var noMatch = document.getElementById('pf-no-match');
  var mode = 'all';
  function apply() {
    var term = search.value.trim().toLowerCase();
    var shown = 0;
    cards.forEach(function (c) {
      var ok = mode === 'all' ||
        (mode === 'fail' && c.getAttribute('data-status') === 'fail') ||
        (mode === 'changes' && c.getAttribute('data-dry') === '0');
      if (ok && term) ok = (c.getAttribute('data-search') || '').indexOf(term) !== -1;
      c.hidden = !ok;
      if (ok) shown++;
    });
    buttons.forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-filter') === mode ? 'true' : 'false');
    });
    if (noMatch) noMatch.hidden = shown !== 0 || cards.length === 0;
  }
  buttons.forEach(function (b) {
    b.addEventListener('click', function () { mode = b.getAttribute('data-filter'); apply(); });
  });
  search.addEventListener('input', apply);
  var full = document.getElementById('pf-print-full');
  if (full) full.addEventListener('change', function () {
    document.body.classList.toggle('print-full', full.checked);
  });
  var printBtn = document.getElementById('pf-print');
  if (printBtn) printBtn.addEventListener('click', function () { window.print(); });
  // A link from the failed-actions list must never land on a filtered-out card.
  document.addEventListener('click', function (e) {
    var a = e.target.closest ? e.target.closest('a[href^="#action-"]') : null;
    if (!a) return;
    var target = document.getElementById(a.getAttribute('href').slice(1));
    if (target && target.hidden) { mode = 'all'; search.value = ''; apply(); }
  });
  bar.hidden = false;
  apply();
})();
