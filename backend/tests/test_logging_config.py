import ast
import importlib.metadata
import importlib.util
import logging
import warnings
from pathlib import Path

import pytest
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from src import logging_config
from src.logging_config import (
    ExcludeTelemetryPlumbingFilter,
    RedactSensitiveQueryParamsFilter,
    _redact_query,
    build_otlp_log_handler,
)


def test_redact_query_strips_sensitive_values():
    redacted = _redact_query("/install/callback?salon_id=42&user_data=eyJp&user_data_sign=abc")
    assert "salon_id=42" in redacted
    assert "user_data=***" in redacted
    assert "user_data_sign=***" in redacted
    assert "eyJp" not in redacted
    assert "abc" not in redacted


def test_redact_query_passthrough_when_no_query_string():
    assert _redact_query("/api/calls") == "/api/calls"


def test_redact_query_passthrough_when_only_safe_params():
    redacted = _redact_query("/api/calls?limit=50&offset=0")
    assert "limit=50" in redacted
    assert "offset=0" in redacted


def test_redact_query_handles_url_encoded_values():
    redacted = _redact_query("/cb?user_data=YWJj%2BdGVzdA%3D%3D&salon_id=1")
    assert "user_data=***" in redacted
    assert "YWJj" not in redacted
    assert "salon_id=1" in redacted


@pytest.mark.parametrize("param", ["token", "password", "api_key", "secret", "auth"])
def test_redact_query_covers_other_sensitive_params(param):
    redacted = _redact_query(f"/some/path?{param}=topsecret")
    assert f"{param}=***" in redacted
    assert "topsecret" not in redacted


def test_filter_rewrites_record_args():
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1", "GET", "/install/callback?user_data=eyJp&salon_id=42", "1.1", 201),
        exc_info=None,
    )
    flt = RedactSensitiveQueryParamsFilter()
    assert flt.filter(record) is True
    rendered = record.getMessage()
    assert "user_data=***" in rendered
    assert "eyJp" not in rendered
    assert "salon_id=42" in rendered


def test_filter_passthrough_for_records_without_args():
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="raw message no args",
        args=None,
        exc_info=None,
    )
    flt = RedactSensitiveQueryParamsFilter()
    assert flt.filter(record) is True
    assert record.getMessage() == "raw message no args"


def test_every_http_client_logger_is_silenced():
    logging_config._logging_configured = False
    logging_config.setup_logging()
    for name in logging_config.HTTP_CLIENT_LOGGERS:
        assert logging.getLogger(name).level == logging.WARNING


def test_http_client_loggers_covers_every_httpx_transport_imported_by_src():
    src = Path(logging_config.__file__).parent
    imported: set[str] = set()
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
    transports = {name for name in imported if name.startswith("httpx")}
    assert transports
    uncovered = transports - set(logging_config.HTTP_CLIENT_LOGGERS)
    assert not uncovered


def test_http_client_loggers_covers_transports_pulled_in_by_dependencies():
    installed: set[str] = set()
    for dist in importlib.metadata.distributions():
        top_level = dist.read_text("top_level.txt")
        if top_level:
            installed.update(top_level.split())
        installed.add((dist.metadata["Name"] or "").replace("-", "_"))
    transports = {name for name in installed if name.startswith("httpx") and importlib.util.find_spec(name)}
    uncovered = transports - set(logging_config.HTTP_CLIENT_LOGGERS)
    assert not uncovered


def _enqueue_handlers(tree: ast.Module) -> list[ast.ExceptHandler]:
    handlers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        enqueues = any(
            isinstance(inner, ast.Attribute) and inner.attr == "kiq" for body in node.body for inner in ast.walk(body)
        )
        if enqueues:
            handlers.extend(node.handlers)
    return handlers


def test_a_swallowed_enqueue_failure_always_keeps_its_traceback():
    src = Path(logging_config.__file__).parent
    checked = 0
    silent = []
    for path in src.rglob("*.py"):
        for handler in _enqueue_handlers(ast.parse(path.read_text(encoding="utf-8"))):
            for node in ast.walk(handler):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in ("warning", "error"):
                    continue
                checked += 1
                if not any(kw.arg == "exc_info" for kw in node.keywords):
                    silent.append(f"{path.relative_to(src)}:{node.lineno}")

    assert checked >= 5
    assert silent == []


def test_every_off_band_model_call_carries_a_named_budget():
    src = Path(logging_config.__file__).parent
    unbounded = []
    checked = 0
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bounded = {
            id(inner)
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncWith)
            and any(
                isinstance(item.context_expr, ast.Call) and getattr(item.context_expr.func, "attr", "") == "timeout"
                for item in node.items
            )
            for inner in ast.walk(node)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Await) or not isinstance(node.value, ast.Call):
                continue
            func = node.value.func
            if getattr(func, "attr", "") != "run" or "agent" not in ast.dump(func):
                continue
            checked += 1
            if id(node) not in bounded:
                unbounded.append(f"{path.relative_to(src)}:{node.lineno}")

    assert checked >= 9
    assert unbounded == []


def test_no_module_rebinds_a_module_level_name_without_using_it():
    src = Path(logging_config.__file__).parent
    scanned = 0
    rebinds = []
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        scanned += 1
        seen: set[str] = set()
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            referenced = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id in seen and target.id not in referenced:
                    rebinds.append(f"{path.relative_to(src)}:{node.lineno} rebinds {target.id}")
                seen.add(target.id)

    assert scanned > 100
    assert rebinds == []


def test_the_otlp_handler_never_exports_the_exporters_own_failures():
    exporter = InMemoryLogRecordExporter()
    with warnings.catch_warnings(action="error", category=DeprecationWarning):
        handler = build_otlp_log_handler(SimpleLogRecordProcessor(exporter))
    app_record = logging.LogRecord("src.handlers.call", logging.INFO, __file__, 1, "call started", None, None)
    plumbing = logging.LogRecord(
        "opentelemetry.exporter.otlp.proto.http._log_exporter",
        logging.ERROR,
        __file__,
        1,
        "Failed to export logs batch due to timeout, max retries or shutdown.",
        None,
        None,
    )
    worker = logging.LogRecord(
        "opentelemetry.sdk._shared_internal", logging.WARNING, __file__, 1, "retrying", None, None
    )

    handler.handle(app_record)
    handler.handle(plumbing)
    handler.handle(worker)

    assert [log.log_record.body for log in exporter.get_finished_logs()] == ["call started"]
    exported = exporter.get_finished_logs()[0]
    assert exported.instrumentation_scope.name == "src.handlers.call"
    assert exported.log_record.attributes["code.file.path"] == __file__
    assert exported.log_record.attributes["code.line.number"] == 1


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("src.handlers.call", True),
        ("uvicorn.access", True),
        ("opentelemetry", False),
        ("opentelemetry.exporter.otlp.proto.http.metric_exporter", False),
        ("opentelemetry_plugin", True),
    ],
)
def test_the_plumbing_filter_matches_the_telemetry_namespace_only(name, kept):
    record = logging.LogRecord(name, logging.ERROR, __file__, 1, "x", None, None)

    assert ExcludeTelemetryPlumbingFilter().filter(record) is kept
