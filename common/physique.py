"""Pompe centrifuge simulée, partagée par le simulateur et l'entraînement.

Principes :
- la charge varie lentement et influence toutes les grandeurs ;
- la température suit avec inertie : elle ne saute jamais ;
- chaque type de panne a sa signature (voir EFFETS) ;
- des perturbations passagères imitent un début de panne puis disparaissent.

LE TEMPS EST ACCÉLÉRÉ : une dégradation qui prendrait des jours ou des semaines
dure ici quelques minutes. Les ordres de grandeur viennent de repères usuels
(ISO 10816 pour la vibration) et non d'un équipement précis.
"""
import random

NOMINAL, PERTURBATION, DEGRADATION, PANNE = "nominal", "perturbation", "degradation", "panne"
PERIODE_S = 2  # secondes entre deux mesures

# Régime moyen : °C, bar, mm/s, m³/h.
TEMPERATURE, PRESSION, VIBRATION, DEBIT = 50.0, 12.7, 1.5, 120.0
INERTIE_S = 30.0  # constante de temps thermique

# Écart à pleine gravité : (température, pression, vibration, débit).
EFFETS = {
    "palier": (58.0, 0.0, 5.0, -4.0),  # frottement : vibre, puis chauffe
    "fuite": (5.0, -6.5, 0.4, -50.0),  # pression et débit s'effondrent, le reste bouge peu
    "cavitation": (4.0, -5.2, 3.8, -45.0),  # pression et débit instables, vibration irrégulière
}
TYPES_PANNE = list(EFFETS)


class Machine:
    def __init__(self, rng=None, p_degradation=0.0015, p_perturbation=0.004):
        self.rng = rng or random.Random()
        self.p_degradation, self.p_perturbation = p_degradation, p_perturbation
        self.etat, self.type_panne, self.cycle, self.duree = NOMINAL, None, 0, 0
        self.gravite = self.charge = 0.0
        self.temperature = TEMPERATURE

    def _passer(self, etat, mini=0, maxi=0):
        self.etat, self.cycle = etat, 0
        self.duree = self.rng.randint(mini, maxi)

    def _evoluer(self):
        self.cycle += 1
        if self.etat == NOMINAL:
            tirage = self.rng.random()
            if tirage < self.p_degradation + self.p_perturbation:
                self.type_panne = self.rng.choice(TYPES_PANNE)
                if tirage < self.p_degradation:
                    self._passer(DEGRADATION, 90, 210)
                else:
                    self._passer(PERTURBATION, 8, 20)
                    self.pic = self.rng.uniform(0.1, 0.35)
        elif self.cycle > self.duree:
            if self.etat == DEGRADATION:
                self._passer(PANNE, 25, 45)
            else:  # fin de perturbation, ou réparation
                self._passer(NOMINAL)
                self.type_panne = None

        avancement = self.cycle / max(self.duree, 1)
        self.gravite = {
            NOMINAL: 0.0,
            PERTURBATION: getattr(self, "pic", 0.0) * (1 - abs(2 * avancement - 1)),
            DEGRADATION: 0.9 * avancement**2,  # lente au début, puis elle s'emballe
            PANNE: 1.0,
        }[self.etat]

    def avancer(self):
        """Fait avancer la machine d'un cycle et retourne une mesure par capteur."""
        self._evoluer()
        g, bruit = self.gravite, self.rng.gauss
        d_temp, d_pres, d_vib, d_deb = EFFETS.get(self.type_panne, (0.0, 0.0, 0.0, 0.0))
        instable = g if self.type_panne == "cavitation" else 0.0

        self.charge = max(-1.0, min(1.0, 0.98 * self.charge + bruit(0, 0.08)))
        cible = TEMPERATURE + 5 * self.charge + g * d_temp
        self.temperature += (cible - self.temperature) * PERIODE_S / INERTIE_S
        pression = PRESSION - 0.5 * self.charge + g * d_pres + bruit(0, 0.08 + 0.7 * instable)
        vibration = VIBRATION + 0.2 * self.charge + g * d_vib + bruit(0, 0.08 + 0.5 * instable)
        # Une pompe plus sollicitée débite plus, à une pression un peu plus basse.
        debit = DEBIT + 6 * self.charge + g * d_deb + bruit(0, 1.0 + 5 * instable)
        return {
            "temperature": round(self.temperature + bruit(0, 0.2), 2),
            "pression": round(max(pression, 0.0), 2),
            "vibration": round(max(vibration, 0.1), 2),
            "debit": round(max(debit, 0.0), 1),
        }
