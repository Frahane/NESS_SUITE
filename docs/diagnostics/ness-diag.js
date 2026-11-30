/* Diagnostic NESS SUITE (aucun DevTools requis) — cible le menu lateral.
   Barre flottante en bas : facteurs a tester UN PAR UN, [0] = tout retirer,
   [Rapport] = mesures a l'ecran, [Copier], [x] = fermer et tout retirer.
   Compatible avec la CSP stricte de /voip : aucune balise <style> n'est creee ;
   les regles sont inserees par l'API CSSOM dans une feuille same-origin existante.
   Temporaire : a retirer apres les tests. */
(() => {
  if (window.__nessDiagLoaded) return;
  window.__nessDiagLoaded = true;

  const FACTORS = {
    B: { label: 'Toutes les bordures du menu supprimees',
         rules: ['.suite-drawer *,.suite-drawer *::before,.suite-drawer *::after{border-width:0!important}'] },
    I: { label: 'Bordures des tuiles d\'icones supprimees',
         rules: ['.suite-drawer .suite-icon-tile{border-width:0!important}'] },
    K: { label: 'Bordures des liens/boutons/badges supprimees',
         rules: ['.suite-drawer .suite-link,.suite-drawer .suite-drawer-theme,.suite-drawer .ness-suite-tools button,.suite-drawer .suite-badge{border-width:0!important}'] },
    R: { label: 'Coins arrondis du menu supprimes',
         rules: ['.suite-drawer *{border-radius:0!important}'] },
    X: { label: 'Zone du menu non defilable',
         rules: ['.suite-drawer-scroll{overflow-y:hidden!important}'] },
    T: { label: 'Pas de transform sur le menu ouvert',
         rules: ['.suite-drawer.open{transform:none!important}'] },
    S: { label: 'Ombre du menu supprimee',
         rules: ['.suite-drawer{box-shadow:none!important}'] },
    O: { label: 'Voile derriere le menu opaque',
         rules: ['.suite-backdrop{background:#02080c!important;transition:none!important}'] }
  };

  // ---- Feuille hote : same-origin et lisible (evite toute balise <style>, bloquee par la CSP de /voip)
  function findHostSheet() {
    const sheets = Array.from(document.styleSheets);
    const preferred = sheets.filter((s) => s.href && s.href.indexOf('suite-nav.css') !== -1).concat(sheets);
    for (const sheet of preferred) {
      try {
        void sheet.cssRules.length;
        if (sheet.href && new URL(sheet.href, location.href).origin !== location.origin) continue;
        return sheet;
      } catch (_) { /* feuille cross-origin : inaccessible */ }
    }
    return null;
  }
  const sheet = findHostSheet();

  const inserted = new Map(); // cle de facteur -> regles CSSOM inserees
  function addRules(key, rules) {
    const list = [];
    rules.forEach((text) => {
      try {
        const index = sheet.insertRule(text, sheet.cssRules.length);
        list.push(sheet.cssRules[index]);
      } catch (_) { /* regle refusee : ignoree */ }
    });
    inserted.set(key, list);
  }
  function removeRules(key) {
    (inserted.get(key) || []).forEach((rule) => {
      const index = Array.prototype.indexOf.call(sheet.cssRules, rule);
      if (index >= 0) sheet.deleteRule(index);
    });
    inserted.delete(key);
  }

  // ---- Interface : styles poses par l'API CSSOM (element.style), jamais par attribut HTML
  const css = (el, text) => { el.style.cssText = text; return el; };
  const BTN = 'min-width:36px;height:34px;margin:2px;padding:0 9px;border:1px solid #0f0;border-radius:6px;background:#000;color:#0f0;font:bold 13px monospace;';
  const bar = css(document.createElement('div'), 'position:fixed;left:0;right:0;bottom:0;z-index:2147483001;display:flex;flex-wrap:wrap;align-items:center;padding:6px;background:#000;border-top:2px solid #0f0;');
  const status = css(document.createElement('div'), 'flex:1 1 100%;color:#0f0;font:11px monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:2px;');
  const pane = css(document.createElement('div'), 'position:fixed;left:0;right:0;bottom:96px;z-index:2147483000;max-height:36vh;overflow:auto;display:none;padding:8px;background:#000;border-top:2px solid #0f0;color:#0f0;font:11px/1.35 monospace;white-space:pre-wrap;word-break:break-all;user-select:text;-webkit-user-select:text;');
  const buttons = {};

  function addButton(key, text, onClick) {
    const b = css(document.createElement('button'), BTN);
    b.type = 'button';
    b.textContent = text;
    b.addEventListener('click', onClick);
    bar.appendChild(b);
    buttons[key] = b;
  }

  function refreshStatus(message) {
    const on = Array.from(inserted.keys());
    status.textContent = message || (on.length ? 'Actifs : ' + on.join('+') : 'Aucun facteur actif');
    Object.keys(FACTORS).forEach((k) => {
      const active = inserted.has(k);
      buttons[k].style.background = active ? '#0f0' : '#000';
      buttons[k].style.color = active ? '#000' : '#0f0';
    });
  }
  function flash(message) { refreshStatus(message); setTimeout(() => refreshStatus(), 2400); }

  // ---- Rapport
  function describe(el) {
    const cs = getComputedStyle(el);
    const name = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
      (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : '');
    return name + ' | pos=' + cs.position + ' | ovf=' + cs.overflowX + '/' + cs.overflowY +
      ' | tf=' + cs.transform + ' | bd=' + (cs.backdropFilter || cs.webkitBackdropFilter || 'none') +
      ' | sh=' + (cs.boxShadow === 'none' ? 'none' : 'oui') + ' | wc=' + cs.willChange;
  }
  function countBorderedRounded(root, selector) {
    let total = 0, bordered = 0;
    root.querySelectorAll(selector).forEach((el) => {
      total += 1;
      const cs = getComputedStyle(el);
      if (parseFloat(cs.borderTopWidth) > 0 && parseFloat(cs.borderTopLeftRadius) > 0 && cs.borderTopStyle !== 'none') bordered += 1;
    });
    return bordered + '/' + total;
  }
  function buildReport() {
    const lines = [];
    const vv = window.visualViewport;
    lines.push('UA: ' + navigator.userAgent);
    lines.push('page: ' + location.pathname + ' | inner=' + innerWidth + 'x' + innerHeight +
      ' visual=' + (vv ? Math.round(vv.width) + 'x' + Math.round(vv.height) : 'n/a') + ' dpr=' + devicePixelRatio);
    lines.push('html.class="' + document.documentElement.className + '" body.class="' + document.body.className + '"');
    lines.push('facteurs actifs: ' + (Array.from(inserted.keys()).join('+') || 'aucun'));
    const drawer = document.getElementById('suite-drawer');
    const scroller = document.getElementById('suite-drawer-scroll') || drawer;
    if (drawer && scroller) {
      lines.push('');
      lines.push('MENU: ouvert=' + drawer.classList.contains('open') +
        ' | defilement clientH=' + scroller.clientHeight + ' scrollH=' + scroller.scrollHeight +
        ' depasse_de=' + (scroller.scrollHeight - scroller.clientHeight) + 'px scrollTop=' + Math.round(scroller.scrollTop));
      lines.push('bordure+arrondi (compte/total): icones=' + countBorderedRounded(drawer, '.suite-nav-icon') +
        ' liens=' + countBorderedRounded(drawer, '.suite-link') +
        ' boutons_outils=' + countBorderedRounded(drawer, '.ness-suite-tools button') +
        ' theme=' + countBorderedRounded(drawer, '.suite-drawer-theme') +
        ' badges=' + countBorderedRounded(drawer, '.suite-badge'));
      lines.push('Chaine d\'ancetres (defilement -> html):');
      for (let el = scroller; el; el = el.parentElement) lines.push('  ' + describe(el));
    } else {
      lines.push('#suite-drawer introuvable');
    }
    const bd = Array.from(document.querySelectorAll('*')).filter((el) => {
      const cs = getComputedStyle(el);
      return (cs.backdropFilter || cs.webkitBackdropFilter || 'none') !== 'none' && el.getClientRects().length > 0;
    }).map((el) => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/)[0] : ''));
    lines.push('');
    lines.push('backdrop-filter actifs (' + bd.length + '): ' + (bd.join(', ') || 'aucun'));
    return lines.join('\n');
  }

  function copyText(text) {
    const fallback = () => {
      const ta = css(document.createElement('textarea'), 'position:fixed;left:0;top:0;opacity:0;');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); flash('Rapport copie'); } catch (_) { flash('Copie impossible : selectionnez le texte'); }
      ta.remove();
    };
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => flash('Rapport copie'), fallback);
        return;
      }
    } catch (_) { /* methode de secours */ }
    fallback();
  }

  // ---- Assemblage
  if (!sheet) {
    css(status, 'flex:1 1 100%;color:#f55;font:12px monospace;padding:4px;');
    status.textContent = 'Aucune feuille de style same-origin accessible : diagnostic impossible sur cette page.';
    bar.appendChild(status);
    document.body.appendChild(bar);
    return;
  }

  Object.keys(FACTORS).forEach((k) => {
    addButton(k, k, () => {
      if (inserted.has(k)) removeRules(k); else addRules(k, FACTORS[k].rules);
      if (pane.style.display !== 'none') pane.textContent = buildReport();
      flash(k + ' : ' + FACTORS[k].label + (inserted.has(k) ? ' = ACTIF' : ' = retire') + ' (fermez/rouvrez le menu)');
    });
  });
  addButton('reset', '0', () => {
    Array.from(inserted.keys()).forEach(removeRules);
    refreshStatus();
  });
  addButton('report', 'Rapport', () => {
    const open = pane.style.display !== 'none';
    pane.style.display = open ? 'none' : 'block';
    if (!open) { pane.style.bottom = bar.offsetHeight + 'px'; pane.textContent = buildReport(); }
  });
  addButton('copy', 'Copier', () => copyText(buildReport()));
  addButton('close', 'x', () => {
    Array.from(inserted.keys()).forEach(removeRules);
    bar.remove();
    pane.remove();
    window.__nessDiagLoaded = false;
  });
  bar.appendChild(status);
  document.body.appendChild(pane);
  document.body.appendChild(bar);
  refreshStatus();
})();
