"""El rate limit no acumula claves para siempre (deps._prune_buckets)."""
from collections import deque

from echo_api import deps


def test_tira_las_claves_viejas_y_deja_las_activas():
    deps._buckets.clear()
    deps._buckets["login:vieja"] = deque([0.0])
    deps._buckets["login:vacia"] = deque()
    deps._buckets["login:activa"] = deque([5000.0])
    deps._prune_buckets(now=5010.0)
    assert set(deps._buckets) == {"login:activa"}
    deps._buckets.clear()
