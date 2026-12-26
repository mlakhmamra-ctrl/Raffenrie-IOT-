"""Comportement simulé d'une machine, partagé par le simulateur et l'entraînement.

Cycle : nominal -> dégradation progressive -> panne -> réparation -> nominal.
Des perturbations passagères ressemblent à un début de dégradation puis
disparaissent : sans elles, la détection serait artificiellement parfaite.
"""
import random

NOMINAL, PERTURBATION, DEGRADATION, PANNE = "nominal", "perturbation", "degradation", "panne"
PERIODE_S = 2  # secondes entre deux mesures

PLAGES = {
    "temperature": {"nominal": (40.0, 60.0), "panne": (131.0, 145.0)},
    "pression": {"nominal": (11.5, 14.0), "panne": (5.0, 7.0)},
    "vibration": {"nominal": (1.0, 2.0), "panne": (4.6, 6.5)},
}


class Machine:
    def __init__(self, rng=None, p_degradation=0.008, p_perturbation=0.01):
        self.rng = rng or random.Random()
        self.p_degradation, self.p_perturbation = p_degradation, p_perturbation
        self.etat, self.cycle, self.duree = NOMINAL, 0, 0

    def _passer(self, etat, mini=0, maxi=0):
        self.etat, self.cycle = etat, 0
        self.duree = self.rng.randint(mini, maxi)

    def avancer(self):
        """Fait avancer la machine d'un cycle et retourne une mesure par capteur."""
        self.cycle += 1
        if self.etat == NOMINAL:
            tirage = self.rng.random()
            if tirage < self.p_degradation:
                self._passer(DEGRADATION, 15, 30)
            elif tirage < self.p_degradation + self.p_perturbation:
                self._passer(PERTURBATION, 3, 8)
        elif self.cycle > self.duree:
            if self.etat == DEGRADATION:
                self._passer(PANNE, 10, 30)
            else:
                self._passer(NOMINAL)
        return {t: self._valeur(t) for t in PLAGES}

    def _valeur(self, type_capteur):
        plages = PLAGES[type_capteur]
        base = self.rng.uniform(*plages["nominal"])
        cible = self.rng.uniform(*plages["panne"])
        if self.etat == PANNE:
            part = 1.0
        elif self.etat == DEGRADATION:
            part = 0.8 * self.cycle / max(self.duree, 1)
        elif self.etat == PERTURBATION:
            part = self.rng.uniform(0.05, 0.3)
        else:
            part = 0.0
        return round(base + part * (cible - base), 2)
