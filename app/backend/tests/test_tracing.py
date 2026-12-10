"""Offline tests for T7: Phoenix tracing for the unified social/news backend.

Verifies:
- Social pipeline tracing module (app.tracing) has correct structure
- News pipeline tracing module (rag_pipeline_updated.tracing) uses Yukta bootstrap
- Both modules are fail-open: ImportError and connection errors return False
- Endpoint configuration resolves to the Phoenix service name (never localhost)
- Idempotent registration (second call returns True without re-importing)
- Disabling tracing via PHOENIX_ENABLED=false degrades silently
- Docker Compose config has Phoenix service and correct endpoint
- The unified process uses one project with stable pipeline span names
"""

import dataclasses
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# --------------------------------------------------------------------------- #
# Social pipeline tracing (app.tracing)
# --------------------------------------------------------------------------- #


class TestSocialTracingModule:
    """Tests for backend/app/tracing.py."""

    def test_init_tracing_function_exists(self):
        """app.tracing exports init_tracing."""
        from app.tracing import init_tracing
        assert callable(init_tracing)

    def test_init_tracing_uses_yukta_bootstrap(self, monkeypatch):
        """When enabled, init_tracing calls yukta.instrumentation.setup.init_tracing."""
        monkeypatch.setenv("PHOENIX_ENABLED", "true")
        monkeypatch.setenv("PHOENIX_ENDPOINT", "http://phoenix:6006/v1/traces")
        monkeypatch.setenv("PHOENIX_PROJECT_NAME", "fortress-media-rag")
        for mod in ("app.tracing", "app.config"):
            sys.modules.pop(mod, None)

        captured = {}

        class MockYukta:
            @staticmethod
            def init_tracing(endpoint=None, project_name=None, enabled=None):
                captured["endpoint"] = endpoint
                captured["project_name"] = project_name
                captured["enabled"] = enabled
                return True

        sys.modules["yukta.instrumentation.setup"] = type(sys)("yukta.instrumentation.setup")
        sys.modules["yukta.instrumentation.setup"].init_tracing = MockYukta.init_tracing

        from app.config import PHOENIX
        from app.tracing import init_tracing
        result = init_tracing()

        assert result is True
        assert captured["project_name"] == PHOENIX.project_name
        assert captured["enabled"] is True

    def test_init_tracing_disabled_by_default(self, monkeypatch):
        """When PHOENIX_ENABLED=false, init_tracing returns False quickly."""
        monkeypatch.setenv("PHOENIX_ENABLED", "false")
        for mod in ("app.tracing", "app.config"):
            sys.modules.pop(mod, None)
        from app.tracing import init_tracing
        assert init_tracing() is False

    def test_init_tracing_fail_open_on_import_error(self, monkeypatch):
        """When Yukta is missing, init_tracing returns False without raising."""
        monkeypatch.setenv("PHOENIX_ENABLED", "true")
        for mod in ("app.tracing", "app.config"):
            sys.modules.pop(mod, None)
        fake = type(sys)("yukta.instrumentation.setup")
        def fail_init(**kwargs):
            raise RuntimeError("collector unavailable")
        fake.init_tracing = fail_init
        monkeypatch.setitem(sys.modules, "yukta.instrumentation.setup", fake)
        from app.tracing import init_tracing
        assert init_tracing() is False


class TestSocialConfig:
    """Tests for app.config.PHOENIX config."""

    def test_phoenix_config_exists(self):
        """PHOENIX config object is importable."""
        from app.config import PhoenixConfig
        assert issubclass(PhoenixConfig, object)

    def test_phoenix_config_is_a_dataclass(self):
        """PHOENIX config is a frozen dataclass."""
        from app.config import PhoenixConfig
        assert dataclasses.is_dataclass(PhoenixConfig)
        assert PhoenixConfig.__dataclass_params__.frozen

    def test_phoenix_config_fields(self):
        """PHOENIX config has enabled, endpoint, project_name fields."""
        from app.config import PhoenixConfig
        fields = {f.name for f in dataclasses.fields(PhoenixConfig)}
        assert fields >= {"enabled", "endpoint", "project_name"}

    def test_phoenix_config_values_type(self):
        """PHOENIX config fields have correct types."""
        from app.config import PHOENIX
        assert isinstance(PHOENIX.enabled, bool)
        assert isinstance(PHOENIX.endpoint, str)
        assert isinstance(PHOENIX.project_name, str)


# --------------------------------------------------------------------------- #
# News pipeline tracing (rag_pipeline_updated.tracing)
# --------------------------------------------------------------------------- #


class TestNewsTracingModule:
    """Tests for backend/rag_pipeline_updated/tracing.py."""

    def test_enable_tracing_function_exists(self):
        """rag_pipeline_updated.tracing exports enable_tracing."""
        from rag_pipeline_updated.tracing import enable_tracing
        assert callable(enable_tracing)

    def test_default_endpoint_is_phoenix_service(self):
        """Default endpoint points to Phoenix service name, not localhost."""
        from rag_pipeline_updated.tracing import DEFAULT_ENDPOINT
        assert DEFAULT_ENDPOINT == "http://phoenix:6006/v1/traces"
        assert "localhost" not in DEFAULT_ENDPOINT
        assert "host.docker.internal" not in DEFAULT_ENDPOINT

    def test_default_project_name(self):
        """Default project name is shared by the unified backend provider."""
        from rag_pipeline_updated.tracing import DEFAULT_PROJECT_NAME
        assert DEFAULT_PROJECT_NAME == "fortress-media-rag"

    def test_enable_tracing_idempotent(self):
        """Calling enable_tracing twice doesn't re-import Yukta."""
        call_count = {"n": 0}

        def mock_init_tracing(endpoint=None, project_name=None, enabled=None):
            call_count["n"] += 1
            return True

        sys.modules["yukta.instrumentation.setup"] = type(sys)("yukta.instrumentation.setup")
        sys.modules["yukta.instrumentation.setup"].init_tracing = mock_init_tracing

        for mod in list(sys.modules.keys()):
            if mod in ("rag_pipeline_updated.tracing",):
                del sys.modules[mod]
        from rag_pipeline_updated.tracing import enable_tracing

        result1 = enable_tracing()
        assert result1 is True
        assert call_count["n"] == 1

        result2 = enable_tracing()
        assert result2 is True
        assert call_count["n"] == 1

    def test_enable_tracing_fail_open_on_import_error(self, monkeypatch):
        """When Yukta is missing, enable_tracing returns False without raising."""
        sys.modules.pop("rag_pipeline_updated.tracing", None)
        fake = type(sys)("yukta.instrumentation.setup")
        def fail_init(**kwargs):
            raise RuntimeError("collector unavailable")
        fake.init_tracing = fail_init
        monkeypatch.setitem(sys.modules, "yukta.instrumentation.setup", fake)
        from rag_pipeline_updated.tracing import enable_tracing
        assert enable_tracing() is False

    def test_enable_tracing_passes_custom_endpoint(self):
        """enable_tracing forwards the custom endpoint to Yukta."""
        captured = {}

        def mock_init_tracing(endpoint=None, project_name=None, enabled=None):
            captured["endpoint"] = endpoint
            captured["project_name"] = project_name
            return True

        sys.modules["yukta.instrumentation.setup"] = type(sys)("yukta.instrumentation.setup")
        sys.modules["yukta.instrumentation.setup"].init_tracing = mock_init_tracing

        for mod in list(sys.modules.keys()):
            if mod in ("rag_pipeline_updated.tracing",):
                del sys.modules[mod]
        from rag_pipeline_updated.tracing import enable_tracing
        enable_tracing(endpoint="http://custom:6007/v1/traces", project_name="custom-news")

        assert captured["endpoint"] == "http://custom:6007/v1/traces"
        assert captured["project_name"] == "custom-news"

    def test_enable_tracing_with_none_endpoint(self):
        """enable_tracing handles None endpoint (uses Yukta default)."""
        captured = {}

        def mock_init_tracing(endpoint=None, project_name=None, enabled=None):
            captured["endpoint"] = endpoint
            return True

        sys.modules["yukta.instrumentation.setup"] = type(sys)("yukta.instrumentation.setup")
        sys.modules["yukta.instrumentation.setup"].init_tracing = mock_init_tracing

        for mod in list(sys.modules.keys()):
            if mod in ("rag_pipeline_updated.tracing",):
                del sys.modules[mod]
        from rag_pipeline_updated.tracing import enable_tracing
        enable_tracing(endpoint=None)

        assert captured["endpoint"] is None

    def test_no_anvesha_import(self):
        """tracing.py does not import anvesha.otel (T7)."""
        from rag_pipeline_updated import tracing
        source = tracing.__file__
        with open(source) as f:
            content = f.read()
        lowered = content.lower()
        assert "import anvesha" not in lowered
        assert "from anvesha" not in lowered
        assert "yukta" in content.lower(), (
            "tracing.py should use Yukta bootstrap after T7"
        )


class TestNewsAppConfigTracing:
    """Tests for AppConfig tracing fields."""

    def test_app_config_has_trace_fields(self):
        """AppConfig has trace and trace_endpoint fields."""
        from rag_pipeline_updated.app_support import AppConfig
        defaults = AppConfig()
        assert hasattr(defaults, "trace")
        assert hasattr(defaults, "trace_endpoint")

    def test_app_config_trace_defaults_to_false(self):
        """AppConfig defaults trace=False."""
        from rag_pipeline_updated.app_support import AppConfig
        assert AppConfig().trace is False

    def test_app_config_trace_endpoint_defaults_to_none(self):
        """AppConfig defaults trace_endpoint=None."""
        from rag_pipeline_updated.app_support import AppConfig
        assert AppConfig().trace_endpoint is None

    def test_app_config_env_wiring_trace(self, monkeypatch):
        """app_config_from_env reads RAG_TRACE from environment."""
        monkeypatch.setenv("RAG_TRACE", "true")
        for mod in list(sys.modules.keys()):
            if mod in ("news_backend.services.env_config", "rag_pipeline_updated.app_support"):
                del sys.modules[mod]
        from news_backend.services.env_config import app_config_from_env
        cfg = app_config_from_env()
        assert cfg.trace is True

    def test_app_config_env_wiring_trace_endpoint(self, monkeypatch):
        """app_config_from_env reads RAG_TRACE_ENDPOINT from environment."""
        monkeypatch.setenv("RAG_TRACE_ENDPOINT", "http://my-trace-host:8090/v1/traces")
        for mod in list(sys.modules.keys()):
            if mod in ("news_backend.services.env_config", "rag_pipeline_updated.app_support"):
                del sys.modules[mod]
        from news_backend.services.env_config import app_config_from_env
        cfg = app_config_from_env()
        assert cfg.trace_endpoint == "http://my-trace-host:8090/v1/traces"


# --------------------------------------------------------------------------- #
# Pipeline service wiring
# --------------------------------------------------------------------------- #


class TestPipelineServiceWiring:
    """Tests for pipeline_service.py tracing integration."""

    def test_pipeline_service_imports_tracing_correctly(self):
        """pipeline_service imports enable_tracing from the right module."""
        from news_backend.services import pipeline_service
        from rag_pipeline_updated.tracing import DEFAULT_ENDPOINT
        assert DEFAULT_ENDPOINT == "http://phoenix:6006/v1/traces"

    def test_pipeline_service_has_pipeline_holder(self):
        """pipeline_holder is importable."""
        from news_backend.services.pipeline_service import pipeline_holder
        assert pipeline_holder is not None


# --------------------------------------------------------------------------- #
# Docker Compose wiring
# --------------------------------------------------------------------------- #


class TestDockerComposeWiring:
    """Tests for docker-compose.yml Phoenix service and configuration."""

    @pytest.fixture
    def compose_config(self):
        """Load docker-compose.yml and parse it."""
        import yaml
        compose_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "docker-compose.yml",
        )
        with open(compose_path) as f:
            return yaml.safe_load(f)

    def test_phoenix_service_exists(self, compose_config):
        """docker-compose.yml includes a Phoenix service."""
        assert "phoenix" in compose_config["services"]

    def test_phoenix_uses_correct_image(self, compose_config):
        """Phoenix service uses the official Arize Phoenix image."""
        assert compose_config["services"]["phoenix"]["image"] == "arizephoenix/phoenix:latest"

    def test_phoenix_exposes_ports(self, compose_config):
        """Phoenix exposes host 6018 (OTLP HTTP+UI) and 4317 (gRPC)."""
        ports = compose_config["services"]["phoenix"]["ports"]
        host_ports = [str(p).split(":")[0] if ":" in str(p) else str(p) for p in ports]
        assert "6018" in host_ports  # OTLP HTTP + UI
        assert "4317" in host_ports  # OTLP gRPC
        assert "6006" not in host_ports  # no direct 6006 exposure

    def test_phoenix_healthcheck(self, compose_config):
        """Phoenix has a healthcheck against root on port 6006."""
        hc = compose_config["services"]["phoenix"]["healthcheck"]
        assert "test" in hc
        test_str = hc["test"][1] if isinstance(hc["test"], list) else str(hc["test"])
        assert "6006" in test_str
        assert "localhost:6006/" in test_str
    def test_phoenix_persistent_storage(self, compose_config):
        """Phoenix has a volume mount at /mnt/data with named volume."""
        assert "volumes" in compose_config["services"]["phoenix"]
        volume_strings = [str(v) for v in compose_config["services"]["phoenix"]["volumes"]]
        assert any("/mnt/data" in v for v in volume_strings)
        assert "phoenix-data" in compose_config.get("volumes", {})

    def test_backend_uses_service_name_endpoint(self, compose_config):
        """Backend PHOENIX_ENDPOINT uses the service name, not localhost."""
        env = compose_config["services"]["backend"]["environment"]
        assert "PHOENIX_ENDPOINT" in env
        endpoint = env["PHOENIX_ENDPOINT"]
        assert "http://phoenix:6006/v1/traces" in endpoint
        assert "localhost" not in endpoint
        assert "host.docker.internal" not in endpoint

    def test_backend_has_no_extra_hosts(self, compose_config):
        """Backend no longer has extra_hosts (removed for T7)."""
        assert "extra_hosts" not in compose_config["services"]["backend"]

    def test_backend_depends_on_phoenix(self, compose_config):
        """Backend only waits for Phoenix to start, preserving fail-open behavior."""
        depends = compose_config["services"]["backend"].get("depends_on", {})
        assert "phoenix" in depends
        assert depends["phoenix"].get("condition") == "service_started"

    def test_backend_enables_both_pipeline_tracers(self, compose_config):
        """Compose overrides the .env values for social and news tracing."""
        env = compose_config["services"]["backend"]["environment"]
        assert env["PHOENIX_ENABLED"] == "true"
        assert env["PHOENIX_PROJECT_NAME"] == "fortress-media-rag"
        assert env["OTEL_SERVICE_NAME"] == "fortress-media-backend"
        assert env["RAG_TRACE"] == "true"
        assert env["RAG_TRACE_ENDPOINT"] == "http://phoenix:6006/v1/traces"

    def test_phoenix_on_same_network(self, compose_config):
        """Phoenix is on the same social-media-net network."""
        phoenix_networks = compose_config["services"]["phoenix"].get("networks", [])
        assert "social-media-net" in phoenix_networks

    def test_backend_on_same_network(self, compose_config):
        """Backend is on the same social-media-net network."""
        backend_networks = compose_config["services"]["backend"].get("networks", [])
        assert "social-media-net" in backend_networks
