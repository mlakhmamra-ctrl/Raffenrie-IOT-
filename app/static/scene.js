// Jumeau 3D de la raffinerie. Les pompes traduisent les mesures : elles vibrent, chauffent et
// débitent selon les capteurs. Sans WebGL, ce fichier ne fait rien et la photo de fond reste.
import * as T from './vendor/three-0.160.1.module.min.js';

const COULEURS = { normal: 0x5cc8d7, attention: 0xf6b95a, critique: 0xff5f52, prediction: 0xb59bff, muet: 0x7d8fa0, maintenance: 0x7d8fa0 };
const calme = matchMedia('(prefers-reduced-motion: reduce)').matches;
const V = (x, y, z) => new T.Vector3(x, y, z);
let hasard = 7;
const alea = () => (hasard = (hasard * 16807) % 2147483647) / 2147483647;

/* ---------- Outils de construction ---------- */
// Fusionne les pièces d'un même matériau : quelques appels de dessin au lieu de centaines.
class Atelier {
  constructor() { this.lots = new Map(); }
  ajouter(materiau, geometrie, position, rotation = [0, 0, 0]) {
    const g = geometrie.index ? geometrie.toNonIndexed() : geometrie;
    g.applyMatrix4(new T.Matrix4().compose(position, new T.Quaternion().setFromEuler(new T.Euler(...rotation)), V(1, 1, 1)));
    if (!this.lots.has(materiau)) this.lots.set(materiau, []);
    this.lots.get(materiau).push(g);
  }
  boite(m, l, h, p, x, y, z, r) { this.ajouter(m, new T.BoxGeometry(l, h, p), V(x, y, z), r); }
  cylindre(m, r1, r2, h, x, y, z, r, n = 28) { this.ajouter(m, new T.CylinderGeometry(r1, r2, h, n), V(x, y, z), r); }
  assembler() {
    const groupe = new T.Group();
    for (const [materiau, geos] of this.lots) {
      const g = new T.BufferGeometry();
      for (const nom of ['position', 'normal']) {
        const tout = new Float32Array(geos.reduce((n, x) => n + x.attributes[nom].array.length, 0));
        let i = 0;
        for (const x of geos) { tout.set(x.attributes[nom].array, i); i += x.attributes[nom].array.length; }
        g.setAttribute(nom, new T.BufferAttribute(tout, 3));
      }
      const maille = new T.Mesh(g, materiau);
      maille.castShadow = maille.receiveShadow = !materiau.transparent;
      groupe.add(maille);
    }
    return groupe;
  }
}
function chemin(points, rayon = 0.5) {
  const c = new T.CurvePath();
  let depart = points[0];
  for (let i = 1; i < points.length - 1; i++) {
    const p = points[i], a = p.clone().lerp(points[i - 1], rayon / p.distanceTo(points[i - 1])), b = p.clone().lerp(points[i + 1], rayon / p.distanceTo(points[i + 1]));
    c.add(new T.LineCurve3(depart, a));
    c.add(new T.QuadraticBezierCurve3(a, p, b));
    depart = b;
  }
  c.add(new T.LineCurve3(depart, points.at(-1)));
  return c;
}
const metal = (color, roughness = 0.38, metalness = 0.75) => new T.MeshStandardMaterial({ color, roughness, metalness });
function textureHalo() {
  const c = document.createElement('canvas');
  c.width = c.height = 64;
  const x = c.getContext('2d'), g = x.createRadialGradient(32, 32, 0, 32, 32, 32);
  g.addColorStop(0, 'rgba(255,255,255,1)');
  g.addColorStop(0.18, 'rgba(255,255,255,.75)');
  g.addColorStop(0.45, 'rgba(255,255,255,.16)');
  g.addColorStop(1, 'rgba(255,255,255,0)');
  x.fillStyle = g;
  x.fillRect(0, 0, 64, 64);
  return new T.CanvasTexture(c);
}

/* ---------- Décor ---------- */
function decor(halo) {
  const a = new Atelier(), lampes = [], scene = new T.Group();
  const acier = metal(0x9fb2c2), sombre = metal(0x3b4e61, 0.55, 0.6), bleu = metal(0x3f6f8c, 0.42, 0.6), blanc = metal(0xc9d3da, 0.5, 0.25), rouge = metal(0xb5513f, 0.5, 0.3);
  const lampe = (x, y, z) => lampes.push(x, y, z);
  const plateforme = (x, y, z, r) => {
    a.cylindre(sombre, r + 0.75, r + 0.75, 0.12, x, y, z);
    a.ajouter(sombre, new T.TorusGeometry(r + 0.72, 0.035, 5, 28), V(x, y + 0.85, z), [Math.PI / 2, 0, 0]);
    for (let i = 0; i < 8; i++) a.boite(sombre, 0.05, 0.85, 0.05, x + Math.cos(i * 0.785) * (r + 0.72), y + 0.43, z + Math.sin(i * 0.785) * (r + 0.72));
    for (let i = 0; i < 3; i++) { const o = alea() * 6.28; lampe(x + Math.cos(o) * (r + 0.8), y + 1, z + Math.sin(o) * (r + 0.8)); }
  };
  const colonne = (x, z, h, r, m = acier) => {
    a.cylindre(m, r, r, h, x, h / 2 + 0.6, z);
    a.ajouter(m, new T.SphereGeometry(r, 28, 12, 0, 6.29, 0, 1.571), V(x, h + 0.6, z));
    a.cylindre(sombre, r * 1.15, r * 1.3, 0.9, x, 0.45, z);
    for (let y = 4; y < h; y += 3.6) plateforme(x, y, z, r);
    for (let y = 2; y < h; y += 2.4) a.cylindre(sombre, r + 0.05, r + 0.05, 0.1, x, y, z);
    a.boite(sombre, 0.4, h, 0.08, x + r + 0.2, h / 2, z);
  };
  const tuyau = (m, r, ...p) => a.ajouter(m, new T.TubeGeometry(chemin(p, 0.9), 70, r, 10), V(0, 0, 0));
  const bac = (x, z, r, h) => {
    a.cylindre(blanc, r, r, h, x, h / 2, z, undefined, 48);
    a.cylindre(blanc, 0.3, r, r * 0.22, x, h + r * 0.11, z, undefined, 48);
    a.ajouter(sombre, new T.TorusGeometry(r + 0.05, 0.05, 5, 48), V(x, h + 0.7, z), [Math.PI / 2, 0, 0]);
    for (let i = 0; i < 26; i++) { const o = 0.6 + i * 0.07; a.boite(sombre, 0.7, 0.08, 0.3, x + Math.cos(o) * (r + 0.35), (i + 1) * h / 26, z + Math.sin(o) * (r + 0.35), [0, -o, 0]); }
    for (let i = 0; i < 5; i++) lampe(x + Math.cos(i * 1.26) * r, h + 0.9, z + Math.sin(i * 1.26) * r);
  };
  const sphere = (x, z, r) => {
    a.ajouter(blanc, new T.SphereGeometry(r, 40, 28), V(x, r + 1.8, z));
    a.ajouter(sombre, new T.TorusGeometry(r + 0.04, 0.07, 6, 48), V(x, r + 1.8, z), [Math.PI / 2, 0, 0]);
    for (let i = 0; i < 8; i++) a.cylindre(sombre, 0.14, 0.14, r + 1.8, x + Math.cos(i * 0.785) * r * 0.95, (r + 1.8) / 2, z + Math.sin(i * 0.785) * r * 0.95, undefined, 8);
    lampe(x, 2 * r + 2.2, z);
  };
  // Structure métallique à étages, comme une unité de craquage.
  const structure = (x, z, l, p, etages) => {
    for (const i of [-1, 0, 1]) for (const j of [-1, 1]) a.boite(sombre, 0.22, etages * 3, 0.22, x + i * l / 2, etages * 1.5, z + j * p / 2);
    for (let e = 1; e <= etages; e++) {
      a.boite(sombre, l + 0.8, 0.14, p + 0.8, x, e * 3, z);
      for (const j of [-1, 1]) { a.boite(sombre, l + 0.8, 0.05, 0.05, x, e * 3 + 0.9, z + j * (p / 2 + 0.38)); a.boite(sombre, 0.1, 4.2, 0.1, x + l / 4 * j, e * 3 - 1.5, z + p / 2, [0, 0, j * 0.75]); }
      if (e < etages) a.cylindre(e % 2 ? bleu : acier, 0.8, 0.8, l * 0.7, x, e * 3 + 1.1, z, [0, 0, Math.PI / 2]);
      for (let i = 0; i < 5; i++) lampe(x + (alea() - 0.5) * l, e * 3 - 0.3, z + p / 2 + 0.2);
    }
  };
  colonne(-15, -14, 21, 1.5); colonne(-10.5, -15, 15, 1.9, bleu); colonne(-6.6, -13.5, 11, 1);
  colonne(9, -16, 25, 1.35); colonne(13, -15, 17, 1.8, bleu); colonne(-24, -22, 18, 1.4, bleu); colonne(24, -26, 22, 1.6);
  tuyau(acier, 0.28, V(-15, 21, -14), V(-15, 24, -14), V(-10.5, 24, -15), V(-10.5, 16, -15));
  tuyau(acier, 0.24, V(9, 25, -16), V(9, 28, -16), V(13, 28, -15), V(13, 18, -15));
  tuyau(bleu, 0.22, V(-6.6, 11, -13.5), V(-6.6, 13, -13.5), V(-3, 13, -13.5), V(-3, 5, -10));
  structure(1.5, -17, 8, 5, 5); structure(20, -15, 7, 5, 4);
  sphere(-21, -9, 3.1); sphere(-28.5, -10, 3.1); bac(29, -10, 4.6, 6); bac(38, -18, 5.5, 7); bac(-37, -20, 5.5, 6.5);
  for (const x of [32, 35.5]) {
    a.cylindre(blanc, 0.55, 1, 24, x, 12, -30);
    for (const y of [23, 20, 17]) a.cylindre(rouge, 0.62 + (23 - y) * 0.018, 0.65 + (23 - y) * 0.018, 1.2, x, y, -30);
  }
  // Rack à tuyauteries, juste derrière les pompes.
  for (let x = -42; x <= 42; x += 6) { a.boite(sombre, 0.25, 5.4, 0.25, x, 2.7, -8.2); a.boite(sombre, 0.25, 5.4, 0.25, x, 2.7, -5.8); a.boite(sombre, 0.25, 0.25, 3.2, x, 3.9, -7); a.boite(sombre, 0.25, 0.25, 3.2, x, 5.4, -7); lampe(x, 5.9, -5.7); }
  for (const [m, y, z, r] of [[acier, 4.25, -7.9, 0.24], [bleu, 4.2, -7.1, 0.2], [acier, 4.2, -6.3, 0.2], [bleu, 5.8, -7.8, 0.28], [acier, 5.75, -6.2, 0.22]]) a.cylindre(m, r, r, 86, 0, y, z, [0, 0, Math.PI / 2], 14);
  // Torchère
  a.cylindre(sombre, 0.22, 0.4, 30, -31, 15, -30);
  scene.add(a.assembler());

  const points = (tableau, color, size) => {
    const g = new T.BufferGeometry();
    g.setAttribute('position', new T.Float32BufferAttribute(tableau, 3));
    return new T.Points(g, new T.PointsMaterial({ map: halo, color, size, transparent: true, depthWrite: false, blending: T.AdditiveBlending, fog: false }));
  };
  scene.add(points(lampes, 0xffa845, 1.9));
  const balises = points([32, 24.6, -30, 35.5, 24.6, -30, 9, 27.3, -16, -15, 23.2, -14], 0xff5a48, 2.6);
  const etoiles = [];
  for (let i = 0; i < 500; i++) { const o = alea() * 6.28, h = 0.18 + alea() * 0.8; etoiles.push(Math.cos(o) * 170 * Math.cos(h), 170 * Math.sin(h), Math.sin(o) * 170 * Math.cos(h)); }
  scene.add(balises, points(etoiles, 0xbfd8ff, 1.1));
  const flamme = new T.Group();
  for (const [couleur, t, y] of [[0xff7a1f, 9, 0.8], [0xffa63d, 5, 1], [0xfff0c0, 2.4, 0.4]]) {
    const s = new T.Sprite(new T.SpriteMaterial({ map: halo, color: couleur, transparent: true, depthWrite: false, blending: T.AdditiveBlending, fog: false }));
    s.scale.set(t * 0.8, t * 1.3, 1);
    s.position.y = y;
    flamme.add(s);
  }
  flamme.position.set(-31, 30.5, -30);
  scene.add(flamme);

  const sol = new T.Mesh(new T.PlaneGeometry(400, 400), new T.MeshStandardMaterial({ color: 0x14283a, roughness: 0.42, metalness: 0.55 }));
  sol.rotation.x = -Math.PI / 2;
  sol.receiveShadow = true;
  const grille = new T.GridHelper(120, 60, 0x2f7f93, 0x1c4559);
  Object.assign(grille.material, { transparent: true, opacity: 0.22 });
  grille.position.y = 0.02;
  scene.add(sol, grille);
  const ciel = new T.Mesh(new T.SphereGeometry(190, 32, 20), new T.ShaderMaterial({
    side: T.BackSide, depthWrite: false,
    vertexShader: 'varying float h; void main(){ h = normalize(position).y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `varying float h; void main(){
      vec3 c = mix(vec3(.93,.47,.24), vec3(.36,.30,.40), smoothstep(-.02,.10,h));
      c = mix(c, vec3(.06,.20,.32), smoothstep(.07,.27,h));
      c = mix(c, vec3(.015,.045,.10), smoothstep(.22,.75,h));
      gl_FragColor = vec4(c, 1.0); }`
  }));
  scene.add(ciel);
  return { scene, flamme, balises };
}

/* ---------- Pompe ---------- */
const AXE = 1.55;
const CAPTEURS = { temperature: V(-1.5, 2.75, 0), vibration: V(0.45, 2.15, 0.1), pression: V(1.45, 3.6, 0), debit: V(3.1, 1.95, 0) };
function pompe(halo) {
  const groupe = new T.Group(), corps = new T.Group(), a = new Atelier(), fixe = new Atelier();
  const peinture = metal(0x2a93a8, 0.32, 0.45), moteur = metal(0x4b7fa6, 0.4, 0.55), acier = metal(0xc3ced6, 0.25, 0.9), sombre = metal(0x33475a, 0.5, 0.6), beton = metal(0x7b8894, 0.9, 0);
  const X = [0, 0, Math.PI / 2];
  fixe.boite(beton, 6, 0.4, 2.7, 0, 0.2, 0);
  fixe.boite(sombre, 5.4, 0.16, 2, 0, 0.48, 0);
  a.cylindre(moteur, 0.82, 0.82, 2.1, -1.5, AXE, 0, X, 40);
  for (let i = 0; i < 13; i++) a.cylindre(moteur, 0.93, 0.93, 0.055, -2.4 + i * 0.15, AXE, 0, X, 40);
  a.cylindre(sombre, 0.86, 0.7, 0.42, -2.78, AXE, 0, X, 40);
  a.boite(moteur, 0.75, 0.42, 0.6, -1.5, AXE + 1, 0);
  for (const x of [-2.1, -0.9]) a.boite(sombre, 0.3, 0.85, 1.5, x, 0.95, 0);
  a.cylindre(peinture, 0.42, 0.5, 0.75, 0.45, AXE, 0, X);
  a.boite(peinture, 0.4, 0.95, 0.7, 0.45, 1, 0);
  a.cylindre(peinture, 1.05, 1.05, 0.62, 1.45, AXE, 0, X, 48);
  a.ajouter(peinture, new T.TorusGeometry(0.86, 0.33, 16, 48), V(1.45, AXE, 0), [0, Math.PI / 2, 0]);
  a.boite(peinture, 0.5, 0.7, 1, 1.45, 0.85, 0);
  a.cylindre(acier, 0.5, 0.5, 0.1, 1.95, AXE, 0, X); a.cylindre(acier, 0.5, 0.5, 0.1, 2.08, AXE, 0, X);
  a.cylindre(acier, 0.42, 0.5, 0.5, 1.45, 2.65, 0); a.cylindre(acier, 0.52, 0.52, 0.1, 1.45, 2.9, 0); a.cylindre(acier, 0.52, 0.52, 0.1, 1.45, 3.03, 0);
  for (let i = 0; i < 8; i++) { const c = Math.cos(i * 0.785) * 0.42, s = Math.sin(i * 0.785) * 0.42; a.cylindre(sombre, 0.045, 0.045, 0.34, 1.45 + c, 2.96, s, undefined, 6); a.cylindre(sombre, 0.045, 0.045, 0.34, 2.02, AXE + c, s, X, 6); }
  corps.add(a.assembler());

  // Arbre et accouplement : la rotation se voit grâce aux boulons.
  const r = new Atelier();
  r.cylindre(acier, 0.13, 0.13, 1.3, 0, 0, 0, X);
  for (const x of [-0.1, 0.1]) r.cylindre(acier, 0.36, 0.36, 0.13, x, 0, 0, X);
  for (let i = 0; i < 6; i++) r.cylindre(sombre, 0.055, 0.055, 0.42, 0, Math.cos(i * 1.047) * 0.27, Math.sin(i * 1.047) * 0.27, X, 6);
  const arbre = r.assembler();
  arbre.position.set(-0.17, AXE, 0);
  corps.add(arbre);

  // Tuyaux translucides : on voit circuler le produit.
  const verre = new T.MeshStandardMaterial({ color: 0x8fe3f0, transparent: true, opacity: 0.22, roughness: 0.08, metalness: 0.2, depthWrite: false });
  const entree = chemin([V(4.1, -0.4, 0), V(4.1, AXE, 0), V(2.1, AXE, 0)]), sortie = chemin([V(1.45, 3.05, 0), V(1.45, 5.4, 0), V(1.45, 5.4, -6.2)], 0.8);
  for (const c of [entree, sortie]) groupe.add(new T.Mesh(new T.TubeGeometry(c, 60, 0.31, 18), verre));
  fixe.cylindre(acier, 0.48, 0.48, 0.12, 4.1, 0.1, 0);
  for (const z of [-2, -4.4]) fixe.cylindre(acier, 0.38, 0.38, 0.1, 1.45, 5.4, z, [Math.PI / 2, 0, 0]);
  groupe.add(fixe.assembler());
  const trajet = [...entree.getSpacedPoints(90), ...sortie.getSpacedPoints(190)], flux = new T.BufferGeometry(), N = 84;
  flux.setAttribute('position', new T.BufferAttribute(new Float32Array(N * 3), 3));
  const gouttes = new T.Points(flux, new T.PointsMaterial({ map: halo, color: 0x8ff2ff, size: 0.62, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
  gouttes.frustumCulled = false;
  groupe.add(gouttes);

  const anneau = new T.Mesh(new T.RingGeometry(3.75, 3.95, 72), new T.MeshBasicMaterial({ transparent: true, side: T.DoubleSide, depthWrite: false }));
  const onde = new T.Mesh(anneau.geometry, anneau.material.clone());
  for (const x of [anneau, onde]) { x.rotation.x = -Math.PI / 2; x.position.y = 0.05; }
  const voyants = Object.fromEntries(Object.entries(CAPTEURS).map(([t, p]) => {
    const s = new T.Sprite(new T.SpriteMaterial({ map: halo, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
    s.position.copy(p).y -= 0.12;
    s.scale.setScalar(0.7);
    corps.add(s);
    return [t, s];
  }));
  groupe.add(corps, anneau, onde);
  const chaud = [moteur, peinture];
  chaud.forEach(m => m.emissive.set(0xff3a12));
  return { groupe, corps, arbre, gouttes, trajet, anneau, onde, voyants, chaud, etat: { niveau: 'muet', mesures: {} }, avance: 0, chaleur: 0 };
}

/* ---------- Scène ---------- */
function creer() {
  const toile = document.getElementById('usine');
  const rendu = new T.WebGLRenderer({ canvas: toile, antialias: true, powerPreference: 'high-performance' });
  rendu.toneMapping = T.ACESFilmicToneMapping;
  rendu.toneMappingExposure = 1.25;
  rendu.shadowMap.enabled = true;
  rendu.shadowMap.type = T.PCFSoftShadowMap;
  rendu.shadowMap.autoUpdate = false;
  const scene = new T.Scene(), camera = new T.PerspectiveCamera(38, 1, 0.5, 420), halo = textureHalo();
  scene.fog = new T.FogExp2(0x24374c, 0.0095);

  // Reflets des métaux : un petit studio de panneaux lumineux.
  const studio = new T.Scene(), panneau = (c, i, l, h, x, y, z) => { const m = new T.Mesh(new T.BoxGeometry(l, h, 0.2), new T.MeshBasicMaterial({ color: new T.Color(c).multiplyScalar(i) })); m.position.set(x, y, z); m.lookAt(0, 0, 0); studio.add(m); };
  studio.background = new T.Color(0x0b1c2e);
  panneau(0xbfe6ff, 7, 9, 3, 0, 9, 3); panneau(0xffa866, 5, 14, 2, 0, 0.5, -10); panneau(0x6fd6ea, 4, 3, 7, -10, 3, 3); panneau(0xffd9a8, 3, 3, 5, 10, 3, 5);
  const pmrem = new T.PMREMGenerator(rendu);
  scene.environment = pmrem.fromScene(studio, 0.03).texture;
  pmrem.dispose();

  const lune = new T.DirectionalLight(0xcfe4ff, 2.1);
  lune.position.set(-14, 26, 20);
  lune.castShadow = true;
  lune.shadow.mapSize.set(2048, 2048);
  lune.shadow.bias = -0.0006;
  Object.assign(lune.shadow.camera, { left: -45, right: 45, top: 35, bottom: -30, far: 90 });
  const couchant = new T.DirectionalLight(0xff9a5c, 1.7);
  couchant.position.set(12, 9, -34);
  scene.add(lune, couchant, new T.HemisphereLight(0x7fb2d6, 0x1a2733, 0.55));
  const fond = decor(halo);
  scene.add(fond.scene);

  const parc = new Map(), position = V(-30, 16, 46), cible = V(0, 5, -6), versPosition = position.clone(), versCible = cible.clone();
  let vue = ['connexion', ''], souris = [0, 0], temps = 0, avant = 0, lenteur = 0, images = 0, qualite = 1.5, prochaine = 0, pas = 20, reprise = 0, attente = 5000;

  function cadrer() {
    const n = parc.size || 1, etroit = innerWidth < 860, m = parc.get(vue[1]);
    let decalage = [0, 0];
    if (vue[0] === 'machine' && m) {
      const p = m.groupe.position;
      versPosition.set(p.x + 4.2, 4.3, p.z + (etroit ? 17 : 12.5));
      versCible.set(p.x + 0.4, 2.3, p.z);
      decalage = etroit ? [0, 0.17] : [-0.12, 0.17];
    } else if (vue[0] === '') {
      const large = Math.min(n, 5) * 8.5;
      versPosition.set(6, 7.5, 21 + large * (etroit ? 0.9 : 0.42) + (n > 5 ? 8 : 0));
      versCible.set(0, 4.6, -3);
      decalage = etroit ? [0, 0] : [-0.06, 0.02];
    } else if (vue[0] === 'connexion') {
      versPosition.set(-20, 9, 34);
      versCible.set(2, 7.5, -10);
    } else {
      versPosition.set(22, 15, 38);
      versCible.set(0, 5, -10);
    }
    // De près, les rangées situées devant la machine observée masqueraient la vue.
    for (const p of parc.values()) p.groupe.visible = !(vue[0] === 'machine' && m) || p.groupe.position.z <= m.groupe.position.z;
    camera.setViewOffset(innerWidth, innerHeight, decalage[0] * innerWidth, decalage[1] * innerHeight, innerWidth, innerHeight);
    if (calme) { position.copy(versPosition); cible.copy(versCible); }
  }
  function taille() {
    rendu.setPixelRatio(Math.min(devicePixelRatio, qualite));
    rendu.setSize(innerWidth, innerHeight, false);
    camera.aspect = innerWidth / innerHeight;
    cadrer();
    camera.updateProjectionMatrix();
  }

  function maj(liste) {
    if (liste.length !== parc.size || liste.some(m => !parc.has(m.id))) {
      const ids = new Set(liste.map(m => m.id));
      for (const [id, p] of parc) if (!ids.has(id)) { scene.remove(p.groupe); p.groupe.traverse(o => { o.geometry?.dispose(); }); parc.delete(id); }
      for (const m of liste) if (!parc.has(m.id)) { const p = pompe(halo); parc.set(m.id, p); scene.add(p.groupe); }
      // Rangées de cinq, dans l'ordre alphabétique pour que chaque pompe garde sa place.
      [...parc.keys()].sort((a, b) => a.localeCompare(b, 'fr', { numeric: true })).forEach((id, i, tous) => {
        const rang = Math.floor(i / 5), dans = Math.min(5, tous.length - rang * 5);
        parc.get(id).groupe.position.set((i % 5 - (dans - 1) / 2) * 9 + (rang % 2) * 4.5, 0, 1 + rang * 8);
      });
      rendu.shadowMap.needsUpdate = true;
      cadrer();
    }
    for (const m of liste) {
      const p = parc.get(m.id);
      p.etat = m;
      p.anneau.material.color.set(COULEURS[m.niveau]);
      p.onde.material.color.set(COULEURS[m.niveau]);
      for (const [t, s] of Object.entries(p.voyants)) { s.visible = Boolean(m.mesures[t]); s.material.color.set(COULEURS[m.mesures[t]?.niveau ?? 'muet']); }
    }
  }

  function animer(p, dt) {
    const { temperature: t, vibration: v, pression: b, debit: d } = p.etat.mesures, flux = d ?? b, connu = p.etat.niveau !== 'muet' || t || v || b;
    // Chaleur : invisible en marche normale, elle monte jusqu'au seuil critique.
    p.chaleur += ((t ? T.MathUtils.clamp((t.part - 0.55) / 0.45, 0, 1) : 0) - p.chaleur) * Math.min(1, dt * 2);
    p.chaud.forEach((m, i) => { m.emissiveIntensity = p.chaleur * (i ? 0.08 : 0.42); });
    if (!calme) {
      // Vibration amplifiée pour être visible, proportionnelle à la mesure.
      const amplitude = v ? 0.05 * v.part ** 2 : 0;
      p.corps.position.set(Math.sin(temps * 71) * amplitude, Math.sin(temps * 83 + 1) * amplitude, Math.sin(temps * 97 + 2) * amplitude);
      if (connu) p.arbre.rotation.x += dt * 9;
      if (connu) p.avance = (p.avance + dt * 0.055 * (flux ? T.MathUtils.clamp(flux.rapport, 0.15, 1.2) : 1)) % 1;
    }
    const tableau = p.gouttes.geometry.attributes.position, n = tableau.count;
    p.gouttes.visible = Boolean(connu);
    for (let i = 0; i < n; i++) { const q = p.trajet[Math.floor((i / n + p.avance) % 1 * p.trajet.length)], d = i * 2.4; tableau.setXYZ(i, q.x + Math.cos(d) * 0.13, q.y + Math.sin(d * 1.7) * 0.13, q.z + Math.sin(d) * 0.13); }
    tableau.needsUpdate = true;
    const alerte = !['normal', 'muet', 'maintenance'].includes(p.etat.niveau), phase = calme ? 0.3 : temps * 0.7 % 1;
    p.anneau.material.opacity = alerte ? 0.95 : 0.55;
    p.onde.visible = alerte;
    p.onde.scale.setScalar(1 + phase * 0.35);
    p.onde.material.opacity = (1 - phase) * 0.8;
  }

  const point = V(0, 0, 0);
  function etiquettes() {
    for (const e of document.querySelectorAll('[data-ancre]')) {
      const [id, capteur] = e.dataset.ancre.split(':'), p = parc.get(id);
      if (!p) { e.hidden = true; continue; }
      point.copy(capteur ? CAPTEURS[capteur] : V(-0.6, 4.1, 0)).add(p.groupe.position).project(camera);
      const zone = e.offsetParent?.getBoundingClientRect();
      if (!zone) continue;
      e.style.transform = `translate(${((point.x + 1) / 2 * innerWidth - zone.left).toFixed(1)}px, ${((1 - point.y) / 2 * innerHeight - zone.top).toFixed(1)}px)`;
      e.classList.toggle('placee', point.z < 1 && p.groupe.visible);
    }
  }

  function image(maintenant) {
    requestAnimationFrame(image);
    if (document.hidden || maintenant < prochaine) return;
    const brut = (maintenant - avant) / 1000, dt = Math.min(0.05, brut);
    avant = maintenant;
    temps += dt;
    // Ordinateur modeste : on réduit la finesse, puis la cadence, plutôt que de le faire ramer.
    // Après une pause, on retente la pleine cadence : le ralentissement était peut-être passager.
    if (pas > 20 && maintenant > reprise) { pas = 20; lenteur = images = 0; }
    else if (pas === 20 && brut < 1) { lenteur += brut; images++; }
    if (images === 40) {
      if (lenteur / images > 0.045 && qualite > 0.6) { qualite = qualite > 1 ? 1 : 0.6; taille(); }
      else if (lenteur / images > 0.12) { pas = 400; reprise = maintenant + attente; attente = Math.min(60000, attente * 2); }
      lenteur = images = 0;
    }
    prochaine = maintenant + pas;
    const k = 1 - Math.exp(-Math.min(1, brut) * 2.4), derive = calme ? 0 : Math.sin(temps * 0.12) * (vue[0] === 'connexion' ? 5 : vue[0] === 'machine' ? 0.9 : 2);
    position.lerp(point.copy(versPosition).add(V(derive + souris[0] * 1.2, -souris[1] * 0.7, 0)), k);
    cible.lerp(versCible, k);
    camera.position.copy(position);
    camera.lookAt(cible);
    camera.updateMatrixWorld();
    for (const p of parc.values()) animer(p, dt);
    fond.balises.material.opacity = calme ? 1 : 0.55 + 0.45 * Math.sin(temps * 2.4);
    fond.flamme.children.forEach((s, i) => { const o = calme ? 0 : Math.sin(temps * (7 + i * 3)) * 0.09 + Math.sin(temps * (13 + i)) * 0.06; s.scale.y = [11.7, 6.5, 3.1][i] * (1 + o); s.position.x = o * 1.6; });
    rendu.render(scene, camera);
    etiquettes();
  }

  addEventListener('resize', taille);
  addEventListener('pointermove', e => { souris = [e.clientX / innerWidth * 2 - 1, e.clientY / innerHeight * 2 - 1]; });
  const rayon = new T.Raycaster();
  function viser(e) {
    if (vue[0] !== '') return null;
    rayon.setFromCamera(new T.Vector2(e.clientX / innerWidth * 2 - 1, 1 - e.clientY / innerHeight * 2), camera);
    for (const [id, p] of parc) if (rayon.intersectObject(p.groupe, true).length) return id;
    return null;
  }
  toile.addEventListener('webglcontextlost', () => document.documentElement.classList.add('sans-3d'));
  taille();
  requestAnimationFrame(image);
  document.documentElement.classList.remove('sans-3d');
  return { maj, viser, vue(nom, id = '') { vue = [nom, id]; cadrer(); } };
}

try { window.Usine = creer(); dispatchEvent(new Event('usine-prete')); } catch (e) { console.warn('Vue 3D indisponible', e.message); }
