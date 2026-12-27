"""Faux automate OPC UA pour tests/usine.sh : quatre valeurs fixes, dont une pression en kPa."""
import asyncio

from asyncua import Server

VALEURS = {"Temperature": 51.0, "Pression_kPa": 1270.0, "Vibration": 1.4, "Debit": 118.0}


async def main():
    serveur = Server()
    await serveur.init()
    serveur.set_endpoint("opc.tcp://0.0.0.0:4840")
    ns = await serveur.register_namespace("usine")
    for nom, valeur in VALEURS.items():
        await serveur.nodes.objects.add_variable(f"ns={ns};s=P101.{nom}", nom, valeur)
    async with serveur:
        await asyncio.Event().wait()


asyncio.run(main())
