"""Banco del índice de búsqueda local (services/embeddings.py): velocidad y si encuentra.

    python bench/embeddings_bench.py reunion.json "¿qué se acordó sobre las plataformas?" "¿quién manda el resumen?"

`reunion.json` es el mismo volcado que usa claude_bench.py ({"lines": [{start_ms, text}]}).
Calcula el vector de cada frase (lo que hace el pipeline al terminar una
reunión), dice cuánto tardó y muestra las tres frases más parecidas a cada
pregunta. No usa la base ni sale del equipo.

Medido el 19/11/2026 en un contenedor con 2 vCPU (como el servidor), modelo
de 8 bits, con una reunión real de 28 minutos (248 frases): ~20 frases por
segundo con 1 hilo (el de fábrica) y ~30 con 2; una pregunta, 6-11 ms; el
proceso crece ~300 MB (modelo 140, tokenizador 50, y lo que usa al calcular).
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _ram_mb() -> float:
    """Memoria del proceso ahora (Linux); 0 donde no se puede leer."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


async def main() -> None:
    import numpy as np

    from echo_api.services import embeddings
    from echo_api.services.ai_settings import EmbeddingsConfig

    if not embeddings.local_available():
        print(f"Falta el modelo en {embeddings.model_dir()} (o onnxruntime / sentencepiece).")
        return
    lines = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["lines"]
    questions = sys.argv[2:] or ["¿qué se acordó?"]
    config = EmbeddingsConfig("local", embeddings.LOCAL_MODEL, "")
    before = _ram_mb()
    started = time.monotonic()
    await embeddings.embed_texts(config, ["calentar"], org_id=None)
    print(f"cargar el modelo: {time.monotonic() - started:.1f} s ({embeddings.LOCAL_THREADS} hilos), +{_ram_mb() - before:.0f} MB de RAM")
    started = time.monotonic()
    vectors = np.array(await embeddings.embed_texts(config, [line["text"] for line in lines], org_id=None))
    seconds = time.monotonic() - started
    print(f"{len(lines)} frases ({sum(len(line['text']) for line in lines)} caracteres) en {seconds:.1f} s = {len(lines) / seconds:.0f} por segundo")
    for question in questions:
        started = time.monotonic()
        query = np.array((await embeddings.embed_texts(config, [question], org_id=None, query=True))[0])
        took = (time.monotonic() - started) * 1000
        scores = vectors @ query
        print(f"\n{question}  ({took:.0f} ms)")
        for index in np.argsort(-scores)[:3]:
            minute, second = divmod(lines[index]["start_ms"] // 1000, 60)
            print(f"  {scores[index]:.3f} [{minute:02d}:{second:02d}] {lines[index]['text'][:160]}")
    print(f"\nRAM del proceso al terminar: {_ram_mb():.0f} MB (el modelo y lo que usó: +{_ram_mb() - before:.0f} MB)")


if __name__ == "__main__":
    asyncio.run(main())
