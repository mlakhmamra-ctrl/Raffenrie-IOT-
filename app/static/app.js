'use strict';

const CAPTEURS = {
  temperature: { nom: 'Température', unite: '°C', dec: 1, defaut: [30, 100] },
  pression: { nom: 'Pression', unite: 'bar', dec: 1, defaut: [4, 15], basse: true },
  vibration: { nom: 'Vibration', unite: 'mm/s', dec: 2, defaut: [0, 6] },
  debit: { nom: 'Débit', unite: 'm³/h', dec: 0, defaut: [40, 150], basse: true }
};
const NIVEAUX = {
  critique: { nom: 'Critique', rang: 0 },
  attention: { nom: 'Attention', rang: 1 },
  prediction: { nom: 'Panne annoncée', rang: 2 },
  muet: { nom: 'Sans données', rang: 3 },
  maintenance: { nom: 'En maintenance', rang: 4 },
  normal: { nom: 'Normal', rang: 5 }
};
// Forme et texte en plus de la couleur : lisible par une personne daltonienne.
const ICONES = {
  critique: '<path d="M8 1 15 15H1z" fill="currentColor"/>',
  attention: '<path d="M8 1 15 8 8 15 1 8z" fill="currentColor"/>',
  prediction: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="2.5"/><path d="M8 4.5V8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="2"/>',
  muet: '<path d="M2 8h12" stroke="currentColor" stroke-width="3"/>',
  maintenance: '<path d="M5 3v10M11 3v10" stroke="currentColor" stroke-width="3"/>',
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

let utilisateur = null, minuterie = null, regles = [], capteurs = [], mesures = [], alarmes = [], reglages = { seuils: [], maintenance: [] };
let filtre = { heures: 24, niveau: '' }, periode = 10, graphiques = {}, passage = 0, tendances = { date: 0, points: [] };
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
// Ne touche à la page que si le contenu change, et rend le focus au lien qui l'avait.
function poser(el, html) {
  if (!el || el._html === html) return;
  const lienActif = el.contains(document.activeElement) && document.activeElement.getAttribute('href');
  el.innerHTML = html;
  el._html = html;
  if (lienActif) el.querySelector(`a[href="${CSS.escape(lienActif)}"]`)?.focus({ preventScroll: true });
}

/* ---------- États ---------- */
// Les seuils propres à la machine passent avant les seuils généraux.
const regle = (type, id) => reglages.seuils.find(s => s.type_capteur === type && s.machine_id === id) ?? regles.find(r => r.type_capteur === type);
const arret = id => reglages.maintenance.find(m => m.machine_id === id);
function niveauMesure(m) {
  const r = regle(m.type_capteur, m.machine_id);
  if (!r) return 'normal';
  const depasse = s => CAPTEURS[m.type_capteur].basse ? m.valeur < s : m.valeur > s;
  return depasse(r.seuil_critique) ? 'critique' : depasse(r.seuil_prevention) ? 'attention' : 'normal';
}
const pire = niveaux => niveaux.reduce((a, b) => NIVEAUX[b].rang < NIVEAUX[a].rang ? b : a, 'normal');
function etatMachine(id) {
  const prevus = capteurs.filter(c => c.machine_id === id).map(c => c.type_capteur);
  const recentes = mesures.filter(m => m.machine_id === id && Date.now() - utc(m.timestamp) < MUET_MS);
  const valeurs = Object.fromEntries(recentes.map(m => [m.type_capteur, m]));
  const ia = arret(id) ? undefined : alarmes.find(a => a.machine_id === id && a.source === 'ia' && a.active);
  const muets = prevus.filter(t => !valeurs[t]);
  const niveaux = recentes.map(niveauMesure);
  if (ia) niveaux.push('prediction');
  if (muets.length) niveaux.push('muet');
  return { id, prevus, valeurs, ia, muets, niveau: arret(id) ? 'maintenance' : pire(niveaux) };
}
const machines = () => [...new Set([...capteurs, ...mesures].map(x => x.machine_id))]
  .map(etatMachine)
  .sort((a, b) => NIVEAUX[a.niveau].rang - NIVEAUX[b.niveau].rang || a.id.localeCompare(b.id, 'fr', { numeric: true }));

const icone = n => `<svg viewBox="0 0 16 16" aria-hidden="true">${ICONES[n]}</svg>`;
const badge = (n, texte) => `<span class="etat ${n}">${icone(n)}${esc(texte ?? NIVEAUX[n].nom)}</span>`;
const lien = id => `<a href="#/machine/${encodeURIComponent(id)}">${esc(id)}</a>`;
const description = id => [...new Set(capteurs.filter(c => c.machine_id === id).map(c => c.description).filter(Boolean))].join(', ');

// Cause annoncée par le modèle, sinon ce que disent les seuils, puis les capteurs muets.
function diagnostic(m) {
  if (arret(m.id)) return `Alarmes suspendues : ${esc(arret(m.id).motif)}`;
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
const suivi = a => a.acquittee_par ? `Vu par <strong>${esc(a.acquittee_par)}</strong>, ${quand(utc(a.acquittee_le))}${a.commentaire ? `<br><span class="unite">${esc(a.commentaire)}</span>` : ''}`
  : a.active ? `<button type="button" data-acquitter="${esc(JSON.stringify({ machine_id: a.machine_id, source: a.source, debut: a.debut }))}">Acquitter</button>` : '<span class="unite">—</span>';
function tableAlarmes(liste, vide, avecMachine = true) {
  if (!liste.length) return `<p class="vide">${esc(vide)}</p>`;
  return `<div class="defile"><table><thead><tr><th>Gravité</th>${avecMachine ? '<th>Machine</th>' : ''}<th>Alarme</th><th class="num">Valeur extrême</th><th>Début</th><th>Durée</th><th>Suivi</th></tr></thead><tbody>${liste.map(a => `
    <tr><td>${badge(a.niveau)}</td>${avecMachine ? `<td>${lien(a.machine_id)}</td>` : ''}<td>${esc(libelleAlarme(a))}</td>
    <td class="num">${pic(a)}</td><td>${quand(utc(a.debut))}</td>
    <td>${a.active ? '<strong>En cours</strong>' : duree(utc(a.fin) - utc(a.debut))}</td><td>${suivi(a)}</td></tr>`).join('')}</tbody></table></div>`;
}

/* ---------- Vue 3D ---------- */
// part : position entre le bas de l'échelle et le seuil critique. rapport : mesure rapportée au seuil d'attention.
function animerUsine() {
  window.Usine?.maj(machines().map(m => ({ id: m.id, niveau: m.niveau, mesures: Object.fromEntries(Object.entries(m.valeurs).map(([t, v]) => {
    const r = regle(t, m.id), min = CAPTEURS[t].defaut[0];
    return [t, { niveau: niveauMesure(v), part: r ? Math.max(0, (v.valeur - min) / (r.seuil_critique - min)) : 0, rapport: r ? v.valeur / r.seuil_prevention : 1 }];
  })) })));
}
function placerCamera() {
  const [nom, arg] = $('#application').hidden ? ['connexion', ''] : route();
  document.documentElement.dataset.vue = nom || 'accueil';
  window.Usine?.vue(nom, arg);
}
addEventListener('usine-prete', () => { animerUsine(); placerCamera(); });

/* ---------- Pages ---------- */
const pages = {};

// Jauge en arc : l'aiguille est l'arc plein, le liseré extérieur montre les zones d'alarme.
function jauge(m, t) {
  const c = CAPTEURS[t], r = regle(t, m.id), v = m.valeurs[t], n = v ? niveauMesure(v) : 'muet', min = c.defaut[0];
  const max = Math.max(c.defaut[1], r ? r.seuil_critique * 1.1 : 0, r ? r.seuil_prevention * 1.1 : 0);
  const part = x => Math.min(100, Math.max(0, (x - min) / (max - min) * 100));
  const zone = (nom, a, b) => b > a ? `<path class="zone z-${nom}" d="M9.3 73.5A47 47 0 1 1 90.7 73.5" pathLength="100" stroke-dasharray="0 ${a.toFixed(1)} ${(b - a).toFixed(1)} 200"/>` : '';
  const p = r && part(r.seuil_prevention), k = r && part(r.seuil_critique);
  const zones = !r ? '' : c.basse ? zone('critique', 0, k) + zone('attention', k, p) : zone('attention', p, k) + zone('critique', k, 100);
  const lu = v ? `${nombre(v.valeur, c.dec)} ${c.unite}, ${NIVEAUX[n].nom.toLowerCase()}` : 'aucune mesure récente';
  return `<div><svg class="jauge" viewBox="0 0 100 80" role="img" aria-label="${c.nom} : ${lu}"><path class="piste" d="M15.4 70A40 40 0 1 1 84.6 70"/>${zones}
    <g class="${n === 'normal' ? '' : n}">${v ? `<path class="arc" d="M15.4 70A40 40 0 1 1 84.6 70" pathLength="100" stroke-dasharray="${Math.max(.1, part(v.valeur)).toFixed(1)} 200"/>` : ''}<text x="50" y="55">${v ? nombre(v.valeur, c.dec) : '—'}</text></g><text class="u" x="50" y="70">${c.unite}</text></svg>${c.nom}${tendance(m.id, t, (max - min) / 8)}</div>`;
}
// Trente dernières minutes. L'amplitude minimale évite de faire passer du bruit pour une dérive.
function tendance(id, t, amplitude) {
  const points = tendances.points.filter(p => p.machine_id === id && p.type_capteur === t), fin = tendances.date;
  let bas = Math.min(...points.map(p => p.valeur)), haut = Math.max(...points.map(p => p.valeur)), avant = -Infinity, d = '';
  if (haut - bas < amplitude) { const milieu = (haut + bas) / 2; bas = milieu - amplitude / 2; haut = milieu + amplitude / 2; }
  for (const p of points) {
    const x = utc(p.timestamp).getTime();
    d += `${x - avant > 90000 ? 'M' : 'L'}${(100 - (fin - x) / 18000).toFixed(1)} ${(24 - (p.valeur - bas) / (haut - bas) * 22).toFixed(1)}`;
    avant = x;
  }
  return `<svg class="tendance" viewBox="0 0 100 26" preserveAspectRatio="none" aria-hidden="true"><path d="${d}"/></svg>`;
}
// Une panne = les alarmes critiques d'une machine séparées de moins d'une minute. Elle compte comme
// anticipée seulement si l'IA l'a annoncée avant le tout premier seuil critique.
function preavis() {
  const critiques = alarmes.filter(a => a.source !== 'ia' && a.critique_debut)
    .map(a => ({ id: a.machine_id, debut: utc(a.critique_debut).getTime(), fin: utc(a.fin).getTime() })).sort((a, b) => a.debut - b.debut);
  const pannes = [];
  for (const c of critiques) {
    const p = pannes.findLast(x => x.id === c.id);
    if (p && c.debut <= p.fin + 60000) p.fin = Math.max(p.fin, c.fin);
    else pannes.push({ ...c });
  }
  const gains = pannes.map(p => p.debut - Math.min(p.debut, ...alarmes
    .filter(a => a.source === 'ia' && a.machine_id === p.id && utc(a.fin).getTime() >= p.debut - 60000).map(a => utc(a.debut).getTime()))).filter(g => g > 0);
  return { pannes: pannes.length, anticipees: gains.length, moyenne: gains.reduce((a, b) => a + b, 0) / gains.length };
}
function indicateurs(liste) {
  const actives = alarmes.filter(a => a.active), critiques = alarmes.filter(a => a.niveau === 'critique'), p = preavis();
  const derniere = Math.max(...critiques.map(a => utc(a.fin).getTime()));
  return [
    ['Machines en bon état', `${liste.filter(m => m.niveau === 'normal').length} sur ${liste.length}`, ''],
    ['Alarmes en cours', actives.length, actives.length ? `dont ${pluriel(actives.filter(a => a.niveau === 'critique').length, 'critique', 'critiques')}` : ''],
    ['Dernière alarme critique', !critiques.length ? 'Aucune' : critiques.some(a => a.active) ? 'En cours' : `il y a ${duree(Date.now() - derniere)}`, ''],
    ["Avance moyenne de l'IA", p.anticipees ? duree(p.moyenne) : '—', p.pannes ? `${p.anticipees} sur ${pluriel(p.pannes, 'panne', 'pannes')} en 24 h` : '']
  ].map(([nom, chiffre, precision]) => `<div><dt>${nom}</dt><dd class="chiffre">${chiffre}</dd>${precision && `<dd class="precision">${precision}</dd>`}</div>`).join('');
}

pages[''] = {
  titre: 'Accueil',
  cadre: `<section class="hero"><h1 id="resume"></h1><div id="resume-action"></div><div id="etiquettes"></div></section>
    <dl class="indicateurs" id="indicateurs"></dl>
    <div class="accueil"><section><h2 class="sur-photo">Vos machines</h2><div class="cartes" id="parc"></div></section>
    <section class="panneau"><header><h2>Dernières alarmes</h2><a href="#/alarmes">Tout voir</a></header><div id="recentes"></div></section></div>`,
  async afficher() {
    this.dessiner();
    if (Date.now() - tendances.date < 30000) return;
    const n = passage, points = await api('/api/trends');
    tendances = { date: Date.now(), points };
    if (n === passage) this.dessiner();
  },
  dessiner() {
    const liste = machines(), anormales = liste.filter(m => !['normal', 'maintenance'].includes(m.niveau));
    poser($('#resume'), !liste.length ? 'Ajoutez votre première machine'
      : !anormales.length ? 'Tout fonctionne normalement'
      : `${pluriel(anormales.length, 'machine demande', 'machines demandent')} votre attention`);
    poser($('#resume-action'), !liste.length ? '<a class="bouton" href="#/machines">Ajouter une machine</a>'
      : anormales.length ? `<a class="bouton" href="#/machine/${encodeURIComponent(anormales[0].id)}">Examiner ${esc(anormales[0].id)}</a>` : '');
    poser($('#etiquettes'), liste.map(m => `<a class="etiquette ${m.niveau}" data-ancre="${esc(m.id)}" href="#/machine/${encodeURIComponent(m.id)}">${icone(m.niveau)}${esc(m.id)}</a>`).join(''));
    poser($('#indicateurs'), indicateurs(liste));
    poser($('#parc'), !liste.length ? '<p class="vide">Aucune machine.</p>' : liste.map(m => `<article class="carte alerte-${m.niveau}"><header><div><h3>${lien(m.id)}</h3></div>${badge(m.niveau)}</header>
      <div class="jauges">${Object.keys(CAPTEURS).filter(t => m.valeurs[t] || m.prevus.includes(t)).map(t => jauge(m, t)).join('')}</div>${m.niveau === 'normal' ? '' : `<p class="constat">${diagnostic(m)}</p>`}</article>`).join(''));
    poser($('#recentes'), !alarmes.length ? '<p class="vide">Aucune alarme ces dernières 24 heures.</p>' : `<ul class="fil">${alarmes.slice(0, 5).map(a => `<li><span class="pastille ${a.niveau}" role="img" aria-label="${NIVEAUX[a.niveau].nom}">${icone(a.niveau)}</span><div><p><strong>${esc(libelleAlarme(a))}</strong></p>
      <p class="quand">${lien(a.machine_id)}, ${a.active ? '<strong>en cours</strong>' : quand(utc(a.debut))}</p></div></li>`).join('')}</ul>`);
  }
};

pages.machine = {
  titre: 'Machine',
  cadre: id => `<div class="entete scene"><div id="m-etiquettes"></div><div><p><a href="#/">Retour à l'accueil</a></p><h1>${esc(id)}</h1><p class="note">${esc(description(id))}</p><p id="m-etat"></p><div class="actions" id="m-actions"></div></div>
    <div class="segment" role="group" aria-label="Période affichée">${[[10, '10 min'], [60, '1 h'], [480, '8 h'], [1440, '24 h']].map(([v, t]) => `<button type="button" data-periode="${v}" aria-pressed="${v === periode}">${t}</button>`).join('')}</div></div>
    <div class="courbes">${Object.entries(CAPTEURS).map(([t, c]) => `<section class="panneau courbe" id="c-${t}"><div class="courbe-infos"><h2>${c.nom}</h2><p class="grand"></p><dl></dl></div><div class="courbe-trace"><canvas role="img" aria-label="Évolution : ${c.nom}"></canvas></div></section>`).join('')}</div>
    <section class="panneau"><header><h2>Alarmes des dernières 24 heures</h2></header><div id="m-alarmes"></div></section>`,
  monter() {
    for (const t of Object.keys(CAPTEURS)) graphiques[t] = creerGraphique($(`#c-${t} canvas`), t);
  },
  async afficher(id) {
    const n = ++passage, m = etatMachine(id);
    poser($('#m-etat'), badge(m.niveau) + (arret(id) ? ` par ${esc(arret(id).par)} depuis ${quand(utc(arret(id).depuis))} : ${esc(arret(id).motif)}` : '') + (m.ia ? ` <strong>${esc(libelleAlarme(m.ia))}</strong>, ${pic(m.ia)}` : ''));
    poser($('#m-actions'), !admin() ? '' : `<button type="button" data-seuils="${esc(id)}">Seuils de cette machine</button>${arret(id) ? `<button type="button" data-reprendre="${esc(id)}">Remettre en surveillance</button>` : `<button type="button" data-arreter="${esc(id)}">Mettre en maintenance</button>`}`);
    poser($('#m-etiquettes'), Object.values(m.valeurs).map(v => `<span class="etiquette ${niveauMesure(v)}" data-ancre="${esc(id)}:${v.type_capteur}">${icone(niveauMesure(v))}${nombre(v.valeur, CAPTEURS[v.type_capteur].dec)} ${CAPTEURS[v.type_capteur].unite}</span>`).join(''));
    for (const [t, c] of Object.entries(CAPTEURS)) {
      const r = regle(t, id), v = m.valeurs[t], signe = c.basse ? '<' : '>';
      $(`#c-${t}`).hidden = !v && !m.prevus.includes(t);
      poser($(`#c-${t} .grand`), v ? `<span class="v ${niveauMesure(v)}">${nombre(v.valeur, c.dec)}</span> <span class="unite">${c.unite}</span>` : '<span class="unite">Aucune mesure récente</span>');
      poser($(`#c-${t} dl`), r ? `<dt>Attention</dt><dd>${signe} ${nombre(r.seuil_prevention, 1)}</dd><dt>Critique</dt><dd>${signe} ${nombre(r.seuil_critique, 1)}</dd>` : '');
    }
    poser($('#m-alarmes'), tableAlarmes(alarmes.filter(a => a.machine_id === id), 'Aucune alarme sur cette machine.', false));
    const points = await api(`/api/history?machine_id=${encodeURIComponent(id)}&minutes=${periode}`);
    if (n === passage) for (const t of Object.keys(graphiques)) tracer(graphiques[t], t, id, points.filter(p => p.type_capteur === t));
  }
};

pages.alarmes = {
  titre: 'Alarmes',
  cadre: () => `<div class="entete"><div><h1>Alarmes</h1></div>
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
  cadre: () => `<div class="entete"><div><h1>Seuils d'alarme</h1><p class="note">Valables pour toutes les machines, sauf celles qui ont leurs propres seuils (page de la machine). À faire valider par le responsable technique.</p></div></div>
    <form id="form-seuils" class="panneau seuils"><div class="defile"><table><thead><tr><th>Grandeur</th><th>Déclenchement</th><th class="num">Attention</th><th class="num">Critique</th><th>Unité</th></tr></thead><tbody>${regles.map(r => { const c = CAPTEURS[r.type_capteur]; return c ? `
      <tr><td><strong>${c.nom}</strong></td><td>${c.basse ? 'Au-dessous du seuil' : 'Au-dessus du seuil'}</td>${[['seuil_prevention', 'attention'], ['seuil_critique', 'critique']].map(([k, l]) => `<td class="num"><input type="number" step="0.1" min="0" max="5000" required name="${r.id}:${k}" value="${r[k]}" aria-label="${c.nom}, seuil ${l}" ${admin() ? '' : 'disabled'}></td>`).join('')}<td>${c.unite}</td></tr>` : ''; }).join('')}</tbody></table></div>
      <header><p class="erreur" role="alert" id="erreur-seuils"></p>${admin() ? '<div class="actions"><button type="reset">Annuler les modifications</button><button class="principal">Enregistrer les seuils</button></div>' : '<p class="note">Seul un administrateur peut modifier les seuils.</p>'}</header></form>`
};

pages.machines = {
  titre: 'Machines',
  cadre: () => `<div class="entete"><div><h1>Machines et capteurs</h1></div>${admin() ? '<button class="principal" type="button" data-ajout>Ajouter une machine</button>' : ''}</div>
    <section class="panneau" id="liste-machines"></section>`,
  afficher() {
    const ids = [...new Set(capteurs.map(c => c.machine_id))];
    poser($('#liste-machines'), !ids.length ? '<p class="vide">Aucune machine enregistrée.</p>' : `<div class="defile"><table><thead><tr><th>Machine</th><th>Capteurs</th><th>Description</th>${admin() ? '<th></th>' : ''}</tr></thead><tbody>${ids.map(id => { const cs = capteurs.filter(c => c.machine_id === id); return `
      <tr><td>${lien(id)}</td><td>${cs.map(c => esc(CAPTEURS[c.type_capteur]?.nom ?? c.type_capteur)).join(', ')}</td><td>${esc(description(id)) || '<span class="unite">—</span>'}</td>${admin() ? `<td class="num"><button class="danger" type="button" data-supprimer="${esc(id)}" aria-label="Supprimer ${esc(id)}">Supprimer</button></td>` : ''}</tr>`; }).join('')}</tbody></table></div>`);
  }
};

pages.services = {
  titre: 'Services',
  cadre: '<div class="entete"><div><h1>Services</h1><p class="note">Arrêter la collecte ou l\'analyse suspend les alarmes.</p><p class="note" id="s-sauvegarde"></p></div></div><section class="panneau" id="s-liste"><p class="vide">Chargement…</p></section>',
  async afficher() {
    const [liste, copie] = await Promise.all([api('/api/pipelines'), api('/api/backups')]);
    poser($('#s-sauvegarde'), copie ? `Dernière sauvegarde de la base : ${quand(utc(copie.timestamp))} (${nombre(copie.octets / 1e6, 1)} Mo).` : 'Base pas encore sauvegardée.');
    poser($('#s-liste'), `<div class="defile"><table><thead><tr><th>Service</th><th>Rôle</th><th>État</th>${admin() ? '<th></th>' : ''}</tr></thead><tbody>${liste.map(p => {
      const [nom, role] = SERVICES[p.name] ?? [p.name, ''], marche = p.status === 'running', fini = p.name === 'spark-train' && p.status === 'exited' && p.exit_code === 0;
      return `<tr><td><strong>${esc(nom)}</strong></td><td>${esc(role)}</td><td>${badge(marche || fini ? 'normal' : p.status === 'not_found' ? 'muet' : 'attention', fini ? 'Terminé' : ETATS_SERVICE[p.status] ?? p.status)}</td>${admin() ? `<td class="num">${['not_found', 'unavailable'].includes(p.status) ? '' : `<button type="button" data-service="${esc(p.name)}" data-action="${marche ? 'stop' : 'start'}">${marche ? 'Arrêter' : fini ? 'Relancer' : 'Démarrer'}</button>`}</td>` : ''}</tr>`;
    }).join('')}</tbody></table></div>`);
  }
};

const ROLES = { admin: 'Administrateur', operator: 'Opérateur' };
pages.administration = {
  titre: 'Comptes',
  cadre: `<div class="entete"><div><h1>Comptes et journal</h1></div><button class="principal" type="button" data-compte>Ajouter un compte</button></div>
    <section class="panneau"><header><h2>Comptes</h2></header><div id="d-comptes"></div></section>
    <section class="panneau"><header><h2>Journal des actions</h2></header><div id="d-journal"></div></section>`,
  async afficher() {
    const [comptes, journal] = await Promise.all([api('/api/users'), api('/api/journal')]);
    poser($('#d-comptes'), `<div class="defile"><table><thead><tr><th>Utilisateur</th><th>Rôle</th><th></th></tr></thead><tbody>${comptes.map(c => `
      <tr><td><strong>${esc(c.username)}</strong></td><td>${esc(ROLES[c.role] ?? c.role)}</td><td class="num">${c.username === utilisateur.username ? '<span class="unite">Votre compte</span>' : `<button type="button" data-modifier="${esc(c.username)}" data-role="${esc(c.role)}">Modifier</button> <button class="danger" type="button" data-retirer="${esc(c.username)}">Supprimer</button>`}</td></tr>`).join('')}</tbody></table></div>`);
    poser($('#d-journal'), !journal.length ? '<p class="vide">Aucune action enregistrée.</p>' : `<div class="defile"><table><thead><tr><th>Date</th><th>Utilisateur</th><th>Action</th></tr></thead><tbody>${journal.map(j => `
      <tr><td>${quand(utc(j.timestamp))}</td><td>${esc(j.utilisateur)}</td><td>${esc(j.action)}</td></tr>`).join('')}</tbody></table></div>`);
  }
};

/* ---------- Courbes ---------- */
const couleur = nom => getComputedStyle(document.documentElement).getPropertyValue(nom).trim();
function degrade({ chart: { ctx, chartArea: z } }) {
  if (!z) return 'transparent';
  const g = ctx.createLinearGradient(0, z.top, 0, z.bottom), accent = couleur('--accent');
  g.addColorStop(0, accent + '55');
  g.addColorStop(1, accent + '00');
  return g;
}
function creerGraphique(canvas, type) {
  const c = CAPTEURS[type], court = periode <= 60;
  const police = { family: 'Manrope, sans-serif', size: 12 }, gris = couleur('--encre-2');
  const ligneSeuil = (nom, tirets) => ({ data: [], borderColor: couleur(nom), borderWidth: 1.5, borderDash: tirets, pointRadius: 0, pointHitRadius: 0 });
  return new Chart(canvas, {
    type: 'line',
    data: { datasets: [
      { data: [], borderColor: couleur('--accent'), borderWidth: 2.5, pointRadius: 0, pointHitRadius: 20, fill: 'start', backgroundColor: degrade },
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
function tracer(g, type, id, points) {
  const fin = Date.now(), debut = fin - periode * 60000, r = regle(type, id);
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
  return pages[nom] && (nom !== 'administration' || admin()) ? [nom, decodeURIComponent(arg)] : ['', ''];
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
  placerCamera();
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
    [capteurs, mesures, alarmes, regles, reglages] = await Promise.all([api('/api/sensors'), api('/api/latest'), api('/api/alarms'), api('/api/rules'), api('/api/machines')]);
    liaison();
    animerUsine();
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
  $('#menu-administration').hidden = !admin();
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
function acquitter(alarme) {
  dialogue(`<h2>Acquitter : ${esc(libelleAlarme({ ...alarmes.find(a => a.debut === alarme.debut && a.source === alarme.source && a.machine_id === alarme.machine_id), ...alarme }))}, ${esc(alarme.machine_id)}</h2>
    <p>Indique à l'équipe que vous vous en occupez et arrête les rappels par e-mail. Si l'alarme devient critique ensuite, elle devra être acquittée de nouveau.</p>
    <label>Commentaire (facultatif) <input name="commentaire" maxlength="500" placeholder="Ronde demandée" autofocus></label>`,
  async d => { await api('/api/alarms/ack', 'POST', { ...alarme, commentaire: d.get('commentaire') }); annoncer('Alarme acquittée.'); });
}
function mettreEnMaintenance(id) {
  dialogue(`<h2>Mettre ${esc(id)} en maintenance</h2>
    <p><strong>Ses alarmes et ses prédictions seront suspendues</strong> jusqu'à la remise en surveillance. Ses mesures restent enregistrées.</p>
    <label>Motif <input name="motif" required maxlength="500" placeholder="Remplacement du palier" autofocus></label>`,
  async d => { await api(`/api/machines/${encodeURIComponent(id)}/maintenance`, 'PUT', { motif: d.get('motif') }); annoncer(`${id} est en maintenance.`); });
}
function remettreEnSurveillance(id) {
  dialogue(`<h2>Remettre ${esc(id)} en surveillance</h2><p>Ses alarmes seront de nouveau actives.</p>`,
    async () => { await api(`/api/machines/${encodeURIComponent(id)}/maintenance`, 'DELETE'); annoncer(`${id} est surveillée.`); });
}
function seuilsMachine(id) {
  const types = Object.keys(CAPTEURS).filter(t => capteurs.some(c => c.machine_id === id && c.type_capteur === t));
  dialogue(`<h2>Seuils de ${esc(id)}</h2><p class="note">Laissez vides les deux cases d'une grandeur pour suivre les seuils généraux.</p>
    ${types.map(t => { const c = CAPTEURS[t], s = reglages.seuils.find(x => x.machine_id === id && x.type_capteur === t), g = regle(t);
      return `<fieldset class="paire"><legend>${c.nom} (${c.unite}), ${c.basse ? 'au-dessous' : 'au-dessus'}</legend>${[['seuil_prevention', 'Attention'], ['seuil_critique', 'Critique']].map(([k, l]) => `<label>${l} <input type="number" step="any" min="0" max="5000" name="${t}:${k}" value="${s ? s[k] : ''}" placeholder="${g ? g[k] : ''}"></label>`).join('')}</fieldset>`; }).join('')}`,
  async d => {
    const changements = [];
    for (const t of types) {
      const p = d.get(`${t}:seuil_prevention`), k = d.get(`${t}:seuil_critique`), url = `/api/machines/${encodeURIComponent(id)}/seuils/${t}`;
      const s = reglages.seuils.find(x => x.machine_id === id && x.type_capteur === t);
      if ((p === '') !== (k === '')) throw new Error(`${CAPTEURS[t].nom} : remplissez les deux seuils, ou aucun.`);
      if (p === '') { if (s) changements.push([url, 'DELETE']); continue; }
      if (CAPTEURS[t].basse ? Number(p) < Number(k) : Number(p) > Number(k)) throw new Error(`${CAPTEURS[t].nom} : le seuil d'attention doit être atteint avant le seuil critique.`);
      if (!s || s.seuil_prevention !== Number(p) || s.seuil_critique !== Number(k)) changements.push([url, 'PUT', { seuil_prevention: Number(p), seuil_critique: Number(k) }]);
    }
    for (const c of changements) await api(...c);
    annoncer(changements.length ? `Seuils de ${id} enregistrés.` : 'Aucune modification à enregistrer.');
  });
}
const champMotDePasse = (nom, texte, requis = true) => `<label>${texte} <input name="${nom}" type="password" autocomplete="new-password" minlength="10" maxlength="255" ${requis ? 'required' : ''}></label>`;
const champRole = role => `<label>Rôle <select name="role">${Object.entries(ROLES).map(([v, t]) => `<option value="${v}" ${v === role ? 'selected' : ''}>${t}</option>`).join('')}</select></label>`;
function ajouterCompte() {
  dialogue(`<h2>Ajouter un compte</h2><label>Utilisateur <input name="username" required maxlength="50" pattern="[A-Za-z0-9._\\-]+" title="Lettres, chiffres, points, tirets" autocomplete="off" autofocus></label>
    ${champMotDePasse('password', 'Mot de passe (10 caractères minimum)')}${champRole('operator')}`,
  async d => { await api('/api/users', 'POST', Object.fromEntries(d)); annoncer(`Compte ${d.get('username')} créé.`); });
}
function modifierCompte(nom, role) {
  dialogue(`<h2>Modifier ${esc(nom)}</h2>${champRole(role)}${champMotDePasse('password', 'Nouveau mot de passe (vide : inchangé)', false)}`,
  async d => { await api(`/api/users/${encodeURIComponent(nom)}`, 'PUT', { ...(d.get('role') !== role && { role: d.get('role') }), ...(d.get('password') && { password: d.get('password') }) }); annoncer(`Compte ${nom} modifié.`); });
}
function supprimerCompte(nom) {
  dialogue(`<h2>Supprimer le compte ${esc(nom)}</h2><p>Cette personne sera déconnectée immédiatement.</p>`,
    async () => { await api(`/api/users/${encodeURIComponent(nom)}`, 'DELETE'); annoncer(`Compte ${nom} supprimé.`); });
}
function changerMotDePasse() {
  dialogue(`<h2>Changer mon mot de passe</h2><label>Mot de passe actuel <input name="ancien" type="password" autocomplete="current-password" required maxlength="255" autofocus></label>
    ${champMotDePasse('nouveau', 'Nouveau mot de passe (10 caractères minimum)')}`,
  async d => { await api('/api/me/password', 'PUT', Object.fromEntries(d)); annoncer('Mot de passe changé.'); });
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
  if (e.target.matches('#page, .hero, #resume')) {
    const id = window.Usine?.viser(e);
    if (id) location.hash = `#/machine/${encodeURIComponent(id)}`;
  }
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.periode) {
    periode = Number(b.dataset.periode);
    ouvrir(false).then(() => $(`[data-periode="${periode}"]`)?.focus());
  } else if ('ajout' in b.dataset) ajouterMachine();
  else if (b.dataset.acquitter) acquitter(JSON.parse(b.dataset.acquitter));
  else if (b.dataset.seuils) seuilsMachine(b.dataset.seuils);
  else if (b.dataset.arreter) mettreEnMaintenance(b.dataset.arreter);
  else if (b.dataset.reprendre) remettreEnSurveillance(b.dataset.reprendre);
  else if ('compte' in b.dataset) ajouterCompte();
  else if (b.dataset.modifier) modifierCompte(b.dataset.modifier, b.dataset.role);
  else if (b.dataset.retirer) supprimerCompte(b.dataset.retirer);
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
$('#compte').addEventListener('click', changerMotDePasse);
$('#deconnexion').addEventListener('click', async () => { await fetch('/api/logout', { method: 'POST' }); location.reload(); });

function appliquerTheme(t) {
  document.documentElement.dataset.theme = t;
  $('#theme').title = t === 'sombre' ? 'Passer au thème clair' : 'Passer au thème sombre';
  $('#theme').setAttribute('aria-label', $('#theme').title);
}
appliquerTheme(localStorage.getItem('theme') === 'clair' ? 'clair' : 'sombre');
$('#theme').addEventListener('click', () => {
  const t = document.documentElement.dataset.theme === 'sombre' ? 'clair' : 'sombre';
  localStorage.setItem('theme', t);
  appliquerTheme(t);
  ouvrir(false);
});

fetch('/api/me').then(r => {
  if (r.ok) return entrer();
  $('#connexion').hidden = false;
  placerCamera();
  $('#form-connexion').username.focus();
}).catch(() => { $('#connexion').hidden = false; $('#erreur-connexion').textContent = 'Serveur injoignable.'; });
