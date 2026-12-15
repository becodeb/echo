"""Familias, sus integrantes, los motivos de reunión y la clasificación.

Clasificar una reunión es decir con qué familia fue, por qué motivo, con qué
gravedad y quién de la familia vino. Va todo junto en un solo PUT porque en la
práctica se completa de una sola sentada, al terminar la reunión.

El router está partido por tema; acá se juntan en uno solo, en el mismo
orden de antes (importa para las rutas que se pisan).
"""
from fastapi import APIRouter

from . import classification, crud, detail, professionals, reasons

router = APIRouter(tags=["families"])
for _module in (crud, professionals, reasons, detail, classification):
    router.include_router(_module.router)
