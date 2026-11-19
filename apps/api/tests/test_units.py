"""Unit tests: fechas relativas, parseo LLM, chunking RAG, contexto del verificador."""
from datetime import date

from echo_api.services.dates import resolve_relative_date
from echo_api.services.llm.base import get_llm_provider, parse_json_loose
from echo_api.services.minutes_gen import _claim_context
from echo_api.services.rag import build_or_tsquery
from echo_api.services.pipeline import _split_sections
from echo_api.services.transcript_util import format_ms

# miércoles 26 de agosto de 2026
REF = date(2026, 8, 26)


class TestFechasRelativas:
    def test_dias_simples(self):
        assert resolve_relative_date("hoy", REF) == REF
        assert resolve_relative_date("mañana", REF) == date(2026, 8, 27)
        assert resolve_relative_date("tomorrow", REF) == date(2026, 8, 27)

    def test_dia_de_semana(self):
        # miércoles → "viernes" = viernes 28
        assert resolve_relative_date("viernes", REF) == date(2026, 8, 28)
        assert resolve_relative_date("el viernes", REF) == date(2026, 8, 28)
        # "miércoles" dicho un miércoles = el próximo (no hoy)
        assert resolve_relative_date("miércoles", REF) == date(2026, 9, 2)
        assert resolve_relative_date("friday", REF) == date(2026, 8, 28)

    def test_en_n_unidades(self):
        assert resolve_relative_date("en 3 días", REF) == date(2026, 8, 29)
        assert resolve_relative_date("en 2 semanas", REF) == date(2026, 9, 9)
        assert resolve_relative_date("in 1 week", REF) == date(2026, 9, 2)

    def test_fecha_explicita(self):
        assert resolve_relative_date("15 de septiembre", REF) == date(2026, 9, 15)
        # mes ya pasado sin año → año próximo
        assert resolve_relative_date("15 de enero", REF) == date(2027, 1, 15)
        assert resolve_relative_date("15/09", REF) == date(2026, 9, 15)
        assert resolve_relative_date("15/09/2027", REF) == date(2027, 9, 15)
        assert resolve_relative_date("2026-10-01", REF) == date(2026, 10, 1)

    def test_expresiones(self):
        assert resolve_relative_date("fin de mes", REF) == date(2026, 8, 31)
        assert resolve_relative_date("la próxima semana", REF) == date(2026, 8, 31)

    def test_no_resoluble(self):
        assert resolve_relative_date("cuando se pueda", REF) is None
        assert resolve_relative_date(None, REF) is None
        assert resolve_relative_date("", REF) is None


class TestParseJsonLoose:
    def test_json_directo(self):
        assert parse_json_loose('{"a": 1}') == {"a": 1}

    def test_json_con_fence(self):
        assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}

    def test_json_con_texto_alrededor(self):
        assert parse_json_loose('Claro, acá está:\n{"a": [1, 2]}\nEspero que sirva') == {"a": [1, 2]}


class TestOrTsquery:
    def test_une_terminos_con_or(self):
        # plainto_tsquery los unía con AND y ninguna pregunta natural matcheaba
        assert build_or_tsquery("¿Qué se dijo sobre el presupuesto?") == (
            "qué | se | dijo | sobre | el | presupuesto"
        )

    def test_descarta_puntuacion_y_tokens_de_una_letra(self):
        assert build_or_tsquery("¿Y el DOE, se aprobó?") == "el | doe | se | aprobó"

    def test_pregunta_sin_lexemas_no_rompe(self):
        assert build_or_tsquery("¿?  !") == ""


class TestProviderGMI:
    def test_defaults_de_gmi(self):
        provider = get_llm_provider("gmi", "k", "MiniMaxAI/MiniMax-M3")
        assert provider.name == "gmi"
        assert provider.base_url == "https://api.gmi-serving.com/v1"
        # GMI no lleva techo de salida: el modelo corta por finish_reason
        assert provider.omit_max_tokens is True

    def test_base_url_override(self):
        provider = get_llm_provider("gmi", "k", "m", base_url="https://proxy.local/v1")
        assert provider.base_url == "https://proxy.local/v1"

    def test_otros_providers_conservan_max_tokens(self):
        assert get_llm_provider("groq", "k", "qwen/qwen3.8-27b").omit_max_tokens is False


class TestCadenaEntreProveedores:
    def test_eslabon_de_otro_proveedor_usa_su_key_del_entorno(self, monkeypatch):
        from echo_api.config import get_settings

        monkeypatch.setattr(get_settings(), "anthropic_api_key", "sk-ant")
        chain = get_llm_provider("deepseek", "sk-ds", "deepseek-v4-pro,anthropic:claude-haiku-5-5")
        first, second = chain.providers
        assert (first.name, first.model, first.api_key) == ("deepseek", "deepseek-v4-pro", "sk-ds")
        assert (second.name, second.model, second.api_key) == ("anthropic", "claude-haiku-5-5", "sk-ant")

    def test_eslabon_sin_key_se_saltea(self, monkeypatch):
        from echo_api.config import get_settings

        monkeypatch.setattr(get_settings(), "anthropic_api_key", "")
        provider = get_llm_provider("deepseek", "k", "deepseek-v4-pro,anthropic:claude-sonnet-5-5")
        assert (provider.name, provider.model) == ("deepseek", "deepseek-v4-pro")

    def test_dos_puntos_de_ollama_no_cambian_de_proveedor(self):
        chain = get_llm_provider("ollama", "", "llama3.1:8b,qwen3:4b")
        assert [(p.name, p.model) for p in chain.providers] == [
            ("ollama", "llama3.1:8b"),
            ("ollama", "qwen3:4b"),
        ]


class TestFormatoChatCompletions:
    def _payload(self, monkeypatch, model: str) -> dict:
        import asyncio

        import httpx

        sent: dict = {}

        async def fake_post(self, url, json=None, headers=None):
            sent.update(json)
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
        provider = get_llm_provider("groq", "k", model)
        asyncio.run(provider.chat("sys", [{"role": "user", "content": "hola"}], 0.2, 1000))
        return sent

    def test_deepseek_va_sin_razonamiento(self, monkeypatch):
        import asyncio

        import httpx

        sent: dict = {}

        async def fake_post(self, url, json=None, headers=None):
            sent.update(json)
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
        provider = get_llm_provider("deepseek", "k", "deepseek-v4-pro")
        asyncio.run(provider.chat("sys", [{"role": "user", "content": "hola"}], 0.1, 400))
        assert sent["thinking"] == {"type": "disabled"}
        assert sent["max_tokens"] == 400

    def test_manda_temperatura_y_techo_de_salida(self, monkeypatch):
        payload = self._payload(monkeypatch, "qwen/qwen3.8-27b")
        assert payload["temperature"] == 0.2 and payload["max_tokens"] == 1000
        assert "reasoning_effort" not in payload


class TestChunking:
    def test_split_sections_respeta_limite(self):
        lines = [
            {"seq": index, "start_ms": index * 1000, "end_ms": index * 1000 + 900, "speaker": "Ana", "text": "palabra " * 50}
            for index in range(40)
        ]
        sections = _split_sections(lines, 3000)
        assert len(sections) > 1
        assert sum(len(section) for section in sections) == 40
        for section in sections:
            size = sum(len(line["text"]) + 30 for line in section)
            assert size <= 3000 + 500  # una línea puede exceder marginalmente

    def test_format_ms(self):
        assert format_ms(0) == "00:00"
        assert format_ms(65_000) == "01:05"
        assert format_ms(3_725_000) == "01:02:05"
        assert format_ms(None) == "--:--"


class TestClaimContext:
    LINES = [
        {"seq": 1, "start_ms": 0, "end_ms": 2000, "speaker": "Ana", "text": "Hola a todos, empecemos"},
        {"seq": 2, "start_ms": 2000, "end_ms": 5000, "speaker": "Marcos", "text": "El presupuesto quedó aprobado ayer"},
        {"seq": 3, "start_ms": 5000, "end_ms": 8000, "speaker": "Ana", "text": "Entonces el lanzamiento se mueve al viernes"},
    ]

    def test_encuentra_por_timestamp(self):
        context = _claim_context("algo cualquiera", 5000, self.LINES, window=1)
        assert any(line["seq"] == 3 for line in context)

    def test_encuentra_por_lexico(self):
        context = _claim_context("el presupuesto fue aprobado", None, self.LINES)
        assert any("presupuesto" in line["text"] for line in context)

    def test_sin_coincidencias(self):
        context = _claim_context("xyzabc", None, self.LINES)
        assert context == []
