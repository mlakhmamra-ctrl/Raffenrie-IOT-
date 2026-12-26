'use strict';

const CAPTEURS = {
  temperature: { nom: 'Température', unite: '°C', dec: 1, defaut: [30, 100] },
  pression: { nom: 'Pression', unite: 'bar', dec: 1, defaut: [4, 15], basse: true },
  vibration: { nom: 'Vibration', unite: 'mm/s', dec: 2, defaut: [0, 6] }
};
const NIVEAUX = {
  critique: { nom: 'Critique', rang: 0 },
  attention: { nom: 'Attention', rang: 1 },
  prediction: { nom: 'Panne annoncée', rang: 2 },
  muet: { nom: 'Sans données', rang: 3 },
  normal: { nom: 'Normal', rang: 4 }
};
// Forme et texte en plus de la couleur : lisible par une personne daltonienne.
const ICONES = {
  critique: '<path d="M8 1 15 15H1z" fill="currentColor"/>',
  attention: '<path d="M8 1 15 8 8 15 1 8z" fill="currentColor"/>',
  prediction: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="2.5"/><path d="M8 4.5V8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="2"/>',
  muet: '<path d="M2 8h12" stroke="currentColor" stroke-width="3"/>',
  normal: '<path d="m2 8 4 4 8-9" fill="none" stroke="currentColor" stroke-width="2.5"/>'
};
const SERVICES = {
  simulateur: ['Simulateur', 'Produit les mesures de démonstration'],
  bridge: ['Collecte', 'Reçoit les mesures des capteurs'],
  'spark-streaming': ['Analyse en continu', 'Vérifie les seuils et prédit les pannes'],
  'spark-train': ['Entraînement du modèle', "S'arrête de lui-même une fois terminé"]
};
const ETATS_SERVICE = { running: 'En marche', exited: 'Arrêté', created: 'Arrêté', restarting: 'Redémarre', not_found: 'Non installé', unavailable: 'État inconnu' };
const MUET_MS = 60000;

const $ = s => document.querySelector(s);
// Toute valeur venant du serveur passe par esc() avant d'entrer dans la page.
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const utc = t => new Date(/Z|[+-]\d\d:\d\d$/.test(t) ? t : t + 'Z');
const nombre = (v, dec) => v.toLocaleString('fr-FR', { minimumFractionDigits: dec, maximumFractionDigits: dec });
const heure = d => d.toLocaleTimeString('fr-FR');
const quand = d => d.toDateString() === new Date().toDateString() ? heure(d)
  : d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'short' }) + ' ' + d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
const pluriel = (n, un, des) => `${n} ${n > 1 ? des : un}`;
const majuscule = s => s.charAt(0).toUpperCase() + s.slice(1);
function duree(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s`;
  return `${Math.floor(s / 3600)} h ${String(Math.floor(s % 3600 / 60)).padStart(2, '0')} min`;
}

let utilisateur = null, minuterie = null, regles = [], capteurs = [], mesures = [], alarmes = [];
let filtre = { heures: 24, niveau: '' }, periode = 10, graphiques = {}, passage = 0;
const admin = () => utilisateur?.role === 'admin';

async function api(url, methode = 'GET', corps) {
  const r = await fetch(url, corps
    ? { method: methode, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corps) }
    : { method: methode });
  if (r.status === 401 && utilisateur) location.reload();
  if (!r.ok) {
    const d = (await r.json().catch(() => ({}))).detail;
    throw new Error(typeof d === 'string' ? d : 'Vérifiez les valeurs saisies.');
  }
  return r.json();
}

let effacement;
function annoncer(texte) {
  $('#message').textContent = texte;
  $('#message').hidden = false;
  clearTimeout(effacement);
  effacement = setTimeout(() => { $('#message').hidden = true; }, 5000);
}
// Ne touche à la page que si le contenu change : le focus et la sélection sont conservés.
function poser(el, html) {
  if (el && el._html !== html) { el.innerHTML = html; el._html = html; }
}

/* ---------- États ---------- */
const regle = type => regles.find(r => r.type_capteur === type);
function niveauMesure(m) {
  const r = regle(m.type_capteur);
  if (!r) return 'normal';
  const depasse = s => CAPTEURS[m.type_capteur].basse ? m.valeur < s : m.valeur > s;
  return depasse(r.seuil_critique) ? 'critique' : depasse(r.seuil_prevention) ? 'attention' : 'normal';
}
const pire = niveaux => niveaux.reduce((a, b) => NIVEAUX[b].rang < NIVEAUX[a].rang ? b : a, 'normal');
function etatMachine(id) {
  const prevus = capteurs.filter(c => c.machine_id === id).map(c => c.type_capteur);
  const recentes = mesures.filter(m => m.machine_id === id && Date.now() - utc(m.timestamp) < MUET_MS);
  const valeurs = Object.fromEntries(recentes.map(m => [m.type_capteur, m]));
  const ia = alarmes.find(a => a.machine_id === id && a.source === 'ia' && a.active);
  const muets = prevus.filter(t => !valeurs[t]);
  const niveaux = recentes.map(niveauMesure);
  if (ia) niveaux.push('prediction');
  if (muets.length) niveaux.push('muet');
  return { id, prevus, valeurs, ia, muets, niveau: pire(niveaux) };
}
const machines = () => [...new Set([...capteurs, ...mesures].map(x => x.machine_id))]
  .map(etatMachine)
  .sort((a, b) => NIVEAUX[a.niveau].rang - NIVEAUX[b.niveau].rang || a.id.localeCompare(b.id, 'fr', { numeric: true }));

const badge = (n, texte) => `<span class="etat ${n}"><svg viewBox="0 0 16 16" aria-hidden="true">${ICONES[n]}</svg>${esc(texte ?? NIVEAUX[n].nom)}</span>`;
const lien = id => `<a href="#/machine/${encodeURIComponent(id)}">${esc(id)}</a>`;
function valeur(m) {
  if (!m) return '<span class="unite">—</span>';
  const c = CAPTEURS[m.type_capteur];
  return `<span class="val ${niveauMesure(m)}">${nombre(m.valeur, c.dec)}</span>`;
}

// Cause annoncée par le modèle, sinon ce que disent les seuils, puis les capteurs muets.
function diagnostic(m) {
  const textes = m.ia ? [libelleAlarme(m.ia)]
    : Object.values(m.valeurs).filter(v => niveauMesure(v) !== 'normal').map(v => libelleAlarme({ source: v.type_capteur }));
  if (m.muets.length) textes.push(`Capteur muet : ${m.muets.map(t => CAPTEURS[t]?.nom.toLowerCase() ?? t).join(', ')}`);
  return textes.length ? esc(textes.join('. ')) : '<span class="unite">Aucune anomalie détectée</span>';
}

/* ---------- Tableau d'alarmes ---------- */
const libelleAlarme = a => a.source === 'ia' ? majuscule(a.cause || 'panne probable')
  : `${CAPTEURS[a.source]?.nom ?? a.source} ${CAPTEURS[a.source]?.basse ? 'basse' : 'élevée'}`;
const pic = a => a.extreme == null ? '—' : a.source === 'ia' ? `risque ${nombre(a.extreme, 0)} %`
  : `${nombre(a.extreme, CAPTEURS[a.source].dec)} <span class="unite">${CAPTEURS[a.source].unite}</span>`;
function tableAlarmes(liste, vide, avecMachine = true) {
  if (!liste.length) return `<p class="vide">${esc(vide)}</p>`;
  return `<div class="defile"><table><thead><tr><th>Gravité</th>${avecMachine ? '<th>Machine</th>' : ''}<th>Alarme</th><th class="num">Valeur extrême</th><th>Début</th><th>Durée</th></tr></thead><tbody>${liste.map(a => `
    <tr><td>${badge(a.niveau)}</td>${avecMachine ? `<td>${lien(a.machine_id)}</td>` : ''}<td>${esc(libelleAlarme(a))}</td>
    <td class="num">${pic(a)}</td><td>${quand(utc(a.debut))}</td>
    <td>${a.active ? '<strong>En cours</strong>' : duree(utc(a.fin) - utc(a.debut))}</td></tr>`).join('')}</tbody></table></div>`;
}

/* ---------- Pages ---------- */
const pages = {};

pages[''] = {
  titre: "Vue d'ensemble",
  cadre: `<div class="entete"><div><h1 id="resume"></h1><p class="note" id="resume-detail"></p></div></div>
    <section class="panneau"><header><h2>Machines</h2></header><div id="parc"></div></section>
    <section class="panneau"><header><h2>Dernières alarmes</h2><a href="#/alarmes">Voir toutes les alarmes</a></header><div id="recentes"></div></section>`,
  afficher() {
    const liste = machines(), anormales = liste.filter(m => m.niveau !== 'normal');
    const critiques = liste.filter(m => m.niveau === 'critique').length;
    poser($('#resume'), !liste.length ? 'Aucune machine enregistrée'
      : !anormales.length ? (liste.length > 1 ? `Les ${liste.length} machines fonctionnent normalement` : 'La machine fonctionne normalement')
      : `${pluriel(anormales.length, 'machine demande', 'machines demandent')} votre attention`);
    poser($('#resume-detail'), !liste.length ? 'Ajoutez une première machine depuis la page Machines.'
      : `${pluriel(liste.length, 'machine surveillée', 'machines surveillées')}${critiques ? `, dont ${critiques} en état critique` : ''}.`);
    poser($('#parc'), !liste.length ? '<p class="vide">Aucune machine.</p>' : `<div class="defile"><table><thead><tr><th>Machine</th><th>État</th>${Object.values(CAPTEURS).map(c => `<th class="num">${c.nom} (${c.unite})</th>`).join('')}<th>Diagnostic</th></tr></thead><tbody>${liste.map(m => `
      <tr><td>${lien(m.id)}</td><td>${badge(m.niveau)}</td>${Object.keys(CAPTEURS).map(t => `<td class="num">${valeur(m.valeurs[t])}</td>`).join('')}
      <td>${diagnostic(m)}</td></tr>`).join('')}</tbody></table></div>`);
    poser($('#recentes'), tableAlarmes(alarmes.slice(0, 8), 'Aucune alarme ces dernières 24 heures.'));
  }
};

pages.machine = {
  titre: 'Machine',
  cadre: id => `<div class="entete"><div><p><a href="#/">Vue d'ensemble</a></p><h1>${esc(id)}</h1><p id="m-etat"></p></div>
    <div class="segment" role="group" aria-label="Période affichée">${[[10, '10 min'], [60, '1 h'], [480, '8 h'], [1440, '24 h']].map(([v, t]) => `<button type="button" data-periode="${v}" aria-pressed="${v === periode}">${t}</button>`).join('')}</div></div>
    <div class="courbes">${Object.entries(CAPTEURS).map(([t, c]) => `<section class="panneau courbe" id="c-${t}"><div class="courbe-infos"><h2>${c.nom}</h2><p class="grand"></p><dl></dl></div><div class="courbe-trace"><canvas role="img" aria-label="Évolution : ${c.nom}"></canvas></div></section>`).join('')}</div>
    <section class="panneau"><header><h2>Alarmes des dernières 24 heures</h2></header><div id="m-alarmes"></div></section>`,
  monter() {
    for (const t of Object.keys(CAPTEURS)) graphiques[t] = creerGraphique($(`#c-${t} canvas`), t);
  },
  async afficher(id) {
    const n = ++passage, m = etatMachine(id);
    poser($('#m-etat'), badge(m.niveau) + (m.ia ? ` <strong>${esc(libelleAlarme(m.ia))}</strong>, ${pic(m.ia)}` : ''));
    for (const [t, c] of Object.entries(CAPTEURS)) {
      const r = regle(t), v = m.valeurs[t], signe = c.basse ? '<' : '>';
      $(`#c-${t}`).hidden = !v && !m.prevus.includes(t);
      poser($(`#c-${t} .grand`), v ? `<span class="v ${niveauMesure(v)}">${nombre(v.valeur, c.dec)}</span> <span class="unite">${c.unite}</span>` : '<span class="unite">Aucune mesure récente</span>');
      poser($(`#c-${t} dl`), r ? `<dt>Attention</dt><dd>${signe} ${nombre(r.seuil_prevention, 1)}</dd><dt>Critique</dt><dd>${signe} ${nombre(r.seuil_critique, 1)}</dd>` : '');
    }
    poser($('#m-alarmes'), tableAlarmes(alarmes.filter(a => a.machine_id === id), 'Aucune alarme sur cette machine.', false));
    const points = await api(`/api/history?machine_id=${encodeURIComponent(id)}&minutes=${periode}`);
    if (n === passage) for (const t of Object.keys(graphiques)) tracer(graphiques[t], t, points.filter(p => p.type_capteur === t));
  }
};

pages.alarmes = {
  titre: 'Alarmes',
  cadre: () => `<div class="entete"><div><h1>Alarmes</h1><p class="note">Les dépassements rapprochés de moins d'une minute sont regroupés en une seule alarme.</p></div>
    <div class="actions"><label>Période <select id="f-heures">${[[24, '24 heures'], [168, '7 jours'], [720, '30 jours']].map(([v, t]) => `<option value="${v}" ${v === filtre.heures ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
    <label>Gravité <select id="f-niveau"><option value="">Toutes</option>${['critique', 'attention', 'prediction'].map(n => `<option value="${n}" ${n === filtre.niveau ? 'selected' : ''}>${NIVEAUX[n].nom}</option>`).join('')}</select></label></div></div>
    <section class="panneau"><div id="a-liste"><p class="vide">Chargement…</p></div></section>`,
  async afficher() {
    const n = ++passage;
    const liste = filtre.heures === 24 ? alarmes : await api(`/api/alarms?heures=${filtre.heures}`);
    if (n === passage) poser($('#a-liste'), tableAlarmes(liste.filter(a => !filtre.niveau || a.niveau === filtre.niveau), 'Aucune alarme pour ces critères.'));
  }
};

pages.seuils = {
  titre: 'Seuils',
  fixe: true,
  cadre: () => `<div class="entete"><div><h1>Seuils d'alarme</h1><p class="note">Ces seuils s'appliquent à toutes les machines, dans les secondes qui suivent l'enregistrement. Ils doivent être validés par le responsable technique du site, selon la documentation du constructeur.</p></div></div>
    <form id="form-seuils" class="panneau seuils"><div class="defile"><table><thead><tr><th>Grandeur</th><th>Déclenchement</th><th class="num">Attention</th><th class="num">Critique</th><th>Unité</th></tr></thead><tbody>${regles.map(r => { const c = CAPTEURS[r.type_capteur]; return c ? `
      <tr><td><strong>${c.nom}</strong></td><td>${c.basse ? 'Au-dessous du seuil' : 'Au-dessus du seuil'}</td>${[['seuil_prevention', 'attention'], ['seuil_critique', 'critique']].map(([k, l]) => `<td class="num"><input type="number" step="0.1" min="0" max="1000" required name="${r.id}:${k}" value="${r[k]}" aria-label="${c.nom}, seuil ${l}" ${admin() ? '' : 'disabled'}></td>`).join('')}<td>${c.unite}</td></tr>` : ''; }).join('')}</tbody></table></div>
      <header><p class="erreur" role="alert" id="erreur-seuils"></p>${admin() ? '<div class="actions"><button type="reset">Annuler les modifications</button><button class="principal">Enregistrer les seuils</button></div>' : '<p class="note">Seul un administrateur peut modifier les seuils.</p>'}</header></form>`
};

pages.machines = {
  titre: 'Machines',
  cadre: () => `<div class="entete"><div><h1>Machines et capteurs</h1><p class="note">Une machine ajoutée ici apparaît aussitôt dans la vue d'ensemble.</p></div>${admin() ? '<button class="principal" type="button" data-ajout>Ajouter une machine</button>' : ''}</div>
    <section class="panneau" id="liste-machines"></section>`,
  afficher() {
    const ids = [...new Set(capteurs.map(c => c.machine_id))];
    poser($('#liste-machines'), !ids.length ? '<p class="vide">Aucune machine enregistrée.</p>' : `<div class="defile"><table><thead><tr><th>Machine</th><th>Capteurs</th><th>Description</th>${admin() ? '<th></th>' : ''}</tr></thead><tbody>${ids.map(id => { const cs = capteurs.filter(c => c.machine_id === id); return `
      <tr><td>${lien(id)}</td><td>${cs.map(c => esc(CAPTEURS[c.type_capteur]?.nom ?? c.type_capteur)).join(', ')}</td><td>${esc([...new Set(cs.map(c => c.description).filter(Boolean))].join(', ')) || '<span class="unite">—</span>'}</td>${admin() ? `<td class="num"><button class="danger" type="button" data-supprimer="${esc(id)}" aria-label="Supprimer ${esc(id)}">Supprimer</button></td>` : ''}</tr>`; }).join('')}</tbody></table></div>`);
  }
};

pages.services = {
  titre: 'Services',
  cadre: '<div class="entete"><div><h1>Services</h1><p class="note">Composants qui collectent et analysent les mesures. Arrêter la collecte ou l\'analyse suspend les alarmes.</p></div></div><section class="panneau" id="s-liste"><p class="vide">Chargement…</p></section>',
  async afficher() {
    const liste = await api('/api/pipelines');
    poser($('#s-liste'), `<div class="defile"><table><thead><tr><th>Service</th><th>Rôle</th><th>État</th>${admin() ? '<th></th>' : ''}</tr></thead><tbody>${liste.map(p => {
      const [nom, role] = SERVICES[p.name] ?? [p.name, ''], marche = p.status === 'running', fini = p.name === 'spark-train' && p.status === 'exited' && p.exit_code === 0;
      return `<tr><td><strong>${esc(nom)}</strong></td><td>${esc(role)}</td><td>${badge(marche || fini ? 'normal' : p.status === 'not_found' ? 'muet' : 'attention', fini ? 'Terminé' : ETATS_SERVICE[p.status] ?? p.status)}</td>${admin() ? `<td class="num">${['not_found', 'unavailable'].includes(p.status) ? '' : `<button type="button" data-service="${esc(p.name)}" data-action="${marche ? 'stop' : 'start'}">${marche ? 'Arrêter' : fini ? 'Relancer' : 'Démarrer'}</button>`}</td>` : ''}</tr>`;
    }).join('')}</tbody></table></div>`);
  }
};

/* ---------- Courbes ---------- */
const couleur = nom => getComputedStyle(document.documentElement).getPropertyValue(nom).trim();
function creerGraphique(canvas, type) {
  const c = CAPTEURS[type], court = periode <= 60;
  const police = { family: 'Plex, sans-serif', size: 12 }, gris = couleur('--encre-2');
  const ligneSeuil = (nom, tirets) => ({ data: [], borderColor: couleur(nom), borderWidth: 1.5, borderDash: tirets, pointRadius: 0, pointHitRadius: 0 });
  return new Chart(canvas, {
    type: 'line',
    data: { datasets: [
      { data: [], borderColor: couleur('--accent'), borderWidth: 2, pointRadius: 0, pointHitRadius: 20 },
      ligneSeuil('--attention', [6, 4]), ligneSeuil('--critique', [])
    ] },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      scales: {
        x: { type: 'linear', grid: { display: false }, border: { color: couleur('--trait') }, ticks: { color: gris, font: police, maxTicksLimit: 7, maxRotation: 0, callback: v => new Date(v).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', ...(court && periode <= 10 ? { second: '2-digit' } : {}) }) } },
        y: { suggestedMin: c.defaut[0], suggestedMax: c.defaut[1], afterFit: axe => { axe.width = 44; }, grid: { color: couleur('--trait') }, border: { display: false }, ticks: { color: gris, font: police, maxTicksLimit: 6 } }
      },
      plugins: {
        legend: { display: false },
        tooltip: { filter: i => i.datasetIndex === 0, displayColors: false, titleFont: police, bodyFont: { ...police, size: 14 }, callbacks: { title: i => i.length ? quand(new Date(i[0].parsed.x)) : '', label: i => `${nombre(i.parsed.y, c.dec)} ${c.unite}` } }
      }
    }
  });
}
function tracer(g, type, points) {
  const fin = Date.now(), debut = fin - periode * 60000, r = regle(type);
  const trou = Math.max(20000, periode * 60000 / 300 * 3);
  const donnees = [];
  for (const p of points) {
    const x = utc(p.timestamp).getTime(), avant = donnees.at(-1);
    // Une coupure de mesures se voit comme une coupure, pas comme une ligne droite.
    if (avant && x - avant.x > trou) donnees.push({ x: avant.x + 1, y: null });
    donnees.push({ x, y: p.valeur });
  }
  g.data.datasets[0].data = donnees;
  for (const [i, k] of [[1, 'seuil_prevention'], [2, 'seuil_critique']]) g.data.datasets[i].data = r ? [{ x: debut, y: r[k] }, { x: fin, y: r[k] }] : [];
  Object.assign(g.options.scales.x, { min: debut, max: fin });
  g.update();
}

/* ---------- Navigation et rafraîchissement ---------- */
function route() {
  const [, nom = '', arg = ''] = location.hash.split('/');
  return pages[nom] ? [nom, decodeURIComponent(arg)] : ['', ''];
}
function ouvrir(deplacerFocus = true) {
  const [nom, arg] = route(), p = pages[nom];
  passage++;
  Object.values(graphiques).forEach(g => g.destroy());
  graphiques = {};
  $('#page').innerHTML = typeof p.cadre === 'function' ? p.cadre(arg) : p.cadre;
  document.title = `${arg || p.titre} | Surveillance de raffinerie`;
  document.querySelectorAll('#menu a').forEach(a => {
    if (a.getAttribute('href') === `#/${nom}` || (nom === 'machine' && a.getAttribute('href') === '#/')) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  p.monter?.();
  if (deplacerFocus) { $('#page').focus({ preventScroll: true }); scrollTo(0, 0); }
  return afficher();
}
async function afficher() {
  const [nom, arg] = route();
  try { await pages[nom].afficher?.(arg); } catch (e) { liaison(e); }
}
function liaison(erreur) {
  const derniere = Math.max(0, ...mesures.map(m => utc(m.timestamp).getTime())), age = Date.now() - derniere;
  const el = $('#liaison'), perdue = erreur || !derniere || age > MUET_MS;
  el.className = perdue ? 'liaison perdue' : 'liaison';
  el.textContent = erreur ? 'Serveur injoignable' : !derniere ? 'Aucune mesure reçue' : perdue ? `Aucune mesure depuis ${duree(age)}` : `Mesures à jour, ${heure(new Date(derniere))}`;
}
async function rafraichir() {
  try {
    [capteurs, mesures, alarmes, regles] = await Promise.all([api('/api/sensors'), api('/api/latest'), api('/api/alarms'), api('/api/rules')]);
    liaison();
    const actives = alarmes.filter(a => a.active).length;
    $('#nb-alarmes').hidden = !actives;
    $('#nb-alarmes').textContent = actives;
    $('#nb-alarmes').setAttribute('aria-label', pluriel(actives, 'alarme en cours', 'alarmes en cours'));
    return true;
  } catch (e) { liaison(e); return false; }
}
async function cycle() {
  if (!document.hidden) { await rafraichir(); if (!pages[route()[0]].fixe) await afficher(); }
  minuterie = setTimeout(cycle, 5000);
}
async function entrer() {
  utilisateur = await api('/api/me');
  $('#connexion').hidden = true;
  $('#application').hidden = false;
  $('#simulation').hidden = !utilisateur.simulation;
  $('#compte').textContent = `${utilisateur.username} (${admin() ? 'administrateur' : 'opérateur'})`;
  await rafraichir();
  await ouvrir(false);
  addEventListener('hashchange', () => ouvrir());
  minuterie = setTimeout(cycle, 5000);
}

/* ---------- Actions ---------- */
function dialogue(html, action) {
  const d = $('#dialogue');
  d.innerHTML = `<form>${html}<p class="erreur" role="alert"></p><div class="actions"><button type="button" data-fermer>Annuler</button><button class="principal">Confirmer</button></div></form>`;
  const f = d.querySelector('form'), ok = f.querySelector('.principal');
  f.querySelector('[data-fermer]').onclick = () => d.close();
  f.onsubmit = async e => {
    e.preventDefault();
    ok.disabled = true;
    try { await action(new FormData(f)); d.close(); await rafraichir(); await afficher(); }
    catch (err) { f.querySelector('.erreur').textContent = err.message; }
    ok.disabled = false;
  };
  d.showModal();
  return f;
}

function ajouterMachine() {
  dialogue(`<h2>Ajouter une machine</h2>
    <label>Identifiant <input name="id" required maxlength="50" pattern="[A-Za-z0-9_\\-]+" title="Lettres, chiffres, tirets" placeholder="P-102" autofocus></label>
    <fieldset><legend>Capteurs installés</legend>${Object.entries(CAPTEURS).map(([t, c]) => `<label class="case"><input type="checkbox" name="types" value="${t}" checked> ${c.nom} (${c.unite})</label>`).join('')}</fieldset>
    <label>Description <input name="description" maxlength="500" placeholder="Pompe d'alimentation, unité 2"></label>`,
  async d => {
    const id = d.get('id'), types = d.getAll('types');
    if (!types.length) throw new Error('Choisissez au moins un capteur.');
    if (types.every(t => capteurs.some(c => c.machine_id === id && c.type_capteur === t))) throw new Error('Ces capteurs existent déjà pour cette machine.');
    for (const t of types) {
      if (!capteurs.some(c => c.machine_id === id && c.type_capteur === t)) await api('/api/sensors', 'POST', { machine_id: id, type_capteur: t, description: d.get('description') });
    }
    annoncer(`Machine ${id} enregistrée.`);
  });
}
function supprimerMachine(id) {
  const f = dialogue(`<h2>Supprimer ${esc(id)}</h2>
    <p>La machine et tout son historique (mesures, alarmes, indicateurs) seront définitivement effacés.</p>
    <label>Pour confirmer, saisissez ${esc(id)} <input name="confirmation" required autocomplete="off" autofocus></label>`,
  async d => {
    if (d.get('confirmation') !== id) throw new Error("L'identifiant saisi ne correspond pas.");
    await api(`/api/sensors/${encodeURIComponent(id)}`, 'DELETE');
    annoncer(`Machine ${id} supprimée.`);
  });
  Object.assign(f.querySelector('.principal'), { className: 'danger', textContent: 'Supprimer définitivement' });
}
function piloter(nom, action) {
  const titre = SERVICES[nom]?.[0] ?? nom, arret = action === 'stop';
  const f = dialogue(`<h2>${arret ? 'Arrêter' : 'Démarrer'} : ${esc(titre)}</h2><p>${arret ? 'La surveillance pourra être interrompue tant que ce service sera arrêté.' : 'Le service démarrera dans quelques secondes.'}</p>`,
    async () => { await api(`/api/pipelines/${nom}/${action}`, 'POST'); annoncer(`${titre} : ${arret ? 'arrêté' : 'démarré'}.`); });
  f.querySelector('.principal').textContent = arret ? 'Arrêter le service' : 'Démarrer le service';
}
async function enregistrerSeuils(f) {
  const erreur = $('#erreur-seuils');
  erreur.textContent = '';
  const nouvelles = regles.map(r => ({ ...r })), touchees = new Set();
  for (const i of f.querySelectorAll('input')) {
    const [id, champ] = i.name.split(':'), r = nouvelles.find(x => x.id === Number(id)), v = i.valueAsNumber;
    if (r[champ] !== v) { r[champ] = v; touchees.add(r); }
  }
  if (!touchees.size) { annoncer('Aucune modification à enregistrer.'); return; }
  for (const r of touchees) {
    const c = CAPTEURS[r.type_capteur];
    if (c.basse ? r.seuil_prevention < r.seuil_critique : r.seuil_prevention > r.seuil_critique) {
      erreur.textContent = `${c.nom} : le seuil d'attention doit être atteint avant le seuil critique.`;
      return;
    }
  }
  try {
    for (const r of touchees) await api(`/api/rules/${r.id}`, 'PUT', { seuil_critique: r.seuil_critique, seuil_prevention: r.seuil_prevention, message_alerte: r.message_alerte || '' });
    await rafraichir();
    await ouvrir(false);
    annoncer('Seuils enregistrés.');
  } catch (e) { erreur.textContent = e.message; }
}

/* ---------- Événements ---------- */
$('#page').addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.periode) {
    periode = Number(b.dataset.periode);
    ouvrir(false).then(() => $(`[data-periode="${periode}"]`)?.focus());
  } else if ('ajout' in b.dataset) ajouterMachine();
  else if (b.dataset.supprimer) supprimerMachine(b.dataset.supprimer);
  else if (b.dataset.service) piloter(b.dataset.service, b.dataset.action);
});
$('#page').addEventListener('change', e => {
  if (e.target.id === 'f-heures') { filtre.heures = Number(e.target.value); afficher(); }
  if (e.target.id === 'f-niveau') { filtre.niveau = e.target.value; afficher(); }
});
$('#page').addEventListener('input', e => {
  if (e.target.closest('#form-seuils')) e.target.classList.toggle('modifie', e.target.value !== e.target.defaultValue);
});
$('#page').addEventListener('reset', e => e.target.querySelectorAll('.modifie').forEach(i => i.classList.remove('modifie')));
$('#page').addEventListener('submit', e => { e.preventDefault(); if (e.target.id === 'form-seuils') enregistrerSeuils(e.target); });
$('#form-connexion').addEventListener('submit', async e => {
  e.preventDefault();
  $('#erreur-connexion').textContent = '';
  try {
    await api('/api/login', 'POST', Object.fromEntries(new FormData(e.target)));
    e.target.reset();
    await entrer();
  } catch (err) { $('#erreur-connexion').textContent = err.message; }
});
$('#deconnexion').addEventListener('click', async () => { await fetch('/api/logout', { method: 'POST' }); location.reload(); });

function appliquerTheme(t) {
  document.documentElement.dataset.theme = t;
  $('#theme').textContent = t === 'sombre' ? 'Thème clair' : 'Thème sombre';
}
appliquerTheme(localStorage.getItem('theme') === 'sombre' ? 'sombre' : 'clair');
$('#theme').addEventListener('click', () => {
  const t = document.documentElement.dataset.theme === 'sombre' ? 'clair' : 'sombre';
  localStorage.setItem('theme', t);
  appliquerTheme(t);
  ouvrir(false);
});

fetch('/api/me').then(r => {
  if (r.ok) return entrer();
  $('#connexion').hidden = false;
  $('#form-connexion').username.focus();
}).catch(() => { $('#connexion').hidden = false; $('#erreur-connexion').textContent = 'Serveur injoignable.'; });
