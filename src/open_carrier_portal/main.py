import base64
import binascii
import logging
import os
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Form, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from open_carrier_portal.adapters.base import MonitoringAdapter
from open_carrier_portal.adapters.observium import ObserviumAdapter
from open_carrier_portal.auth import AuthenticationService, Principal
from open_carrier_portal.circuits import CircuitReader
from open_carrier_portal.company_policies import source_fingerprint
from open_carrier_portal.config import Settings
from open_carrier_portal.diagnostics import (
    configure_logging,
    install_request_logging,
    log_context,
    log_event,
    log_failure,
)
from open_carrier_portal.errors import (
    AuthenticationError,
    ConfigurationError,
    ConnectorError,
    IntegrationUnavailableError,
    ResourceNotFoundError,
    SourceDatabaseError,
    UpstreamResponseError,
)
from open_carrier_portal.live_contract import CircuitSummary
from open_carrier_portal.models import (
    Alarm,
    CapabilitySet,
    CircuitDetails,
    CircuitPath,
    Device,
    ErrorResponse,
    Interface,
    MetricSeries,
    Page,
    TokenResponse,
)
from open_carrier_portal.portal_agent import DEFAULT_CONNECTION_FILE
from open_carrier_portal.repository import Repository
from open_carrier_portal.security import CursorCodec, TokenCodec
from open_carrier_portal.source_database import (
    SourceDatabase,
    configured_source_database,
)

bearer_scheme = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


def create_app(
    settings: Settings,
    *,
    repository: Repository | None = None,
    adapter: MonitoringAdapter | None = None,
    source_database: SourceDatabase | None = None,
    admin_base_url: str | None = None,
    connection_file: Path = DEFAULT_CONNECTION_FILE,
) -> FastAPI:
    configure_logging()
    repository = repository or Repository(settings.database_path, settings.token_signing_key)
    repository.initialize()
    from open_carrier_portal.admin import configured_settings, create_admin_app
    from open_carrier_portal.admin_store import AdminStore

    admin_store = AdminStore(settings.database_path)
    admin_store.initialize()
    environment_settings = settings
    configuration_error = ""
    active_share_source: str | None = None
    phase = "integration_settings"
    try:
        with log_context(admin_store):
            settings = configured_settings(settings, admin_store)
        if source_database is None and settings.source_database_profile:
            phase = "database_configuration"
            profile = repository.get_source_database_profile(settings.source_database_profile)
            if profile is None or not profile.enabled:
                raise ConfigurationError("selected source profile is missing or disabled")
            source_database = configured_source_database(
                driver=profile.driver,
                host=profile.host,
                port=profile.port,
                database_name=profile.database_name,
                username=profile.username,
                password_env_var=profile.password_env_var,
                tls_ca_path=profile.tls_ca_path,
                allow_insecure=profile.allow_insecure,
                timeout_seconds=profile.timeout_seconds,
                mapping_json=profile.mapping_json,
                environment=os.environ,
                metadata_path=settings.database_path,
            )
            active_share_source = source_fingerprint(profile)
        if adapter is None and settings.observium_enabled:
            phase = "observium_configuration"
            adapter = ObserviumAdapter(
                base_url=settings.observium_base_url or "",
                api_token=settings.observium_api_token or "",
                repository=repository,
                timeout_seconds=settings.observium_timeout_seconds,
                ca_bundle=settings.observium_ca_bundle,
            )
    except (ValueError, OSError, httpx.InvalidURL) as exc:
        with log_context(admin_store):
            log_failure("app", f"startup.{phase}", exc)
        configuration_error = (
            "Integration configuration is invalid. Check the selected source profile, mapping, "
            "TLS CA paths, saved database credentials, and source/Observium secret environment "
            "variables, "
            "then restart the connector."
        )
        logger.error(configuration_error)
    token_codec = TokenCodec(
        issuer=settings.issuer_url,
        audience=settings.token_audience,
        signing_key=settings.token_signing_key,
        key_id=settings.token_key_id,
        ttl_seconds=settings.access_token_ttl_seconds,
    )
    auth_service = AuthenticationService(repository, token_codec)
    cursor_codec = CursorCodec(settings.token_signing_key)
    admin_app = create_admin_app(
        environment_settings,
        base_url=admin_base_url or settings.issuer_url,
        connection_file=connection_file,
        configuration_error=configuration_error,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        try:
            async with admin_app.router.lifespan_context(admin_app):
                yield
        finally:
            close = getattr(adapter, "close", None)
            if close is not None:
                await close()

    app = FastAPI(
        title="Open Carrier Portal Connector",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.repository = repository
    app.state.adapter = adapter
    app.state.source_database = source_database
    app.state.auth_service = auth_service
    app.state.admin_store = admin_app.state.admin_store
    app.state.admin_app = admin_app
    log_event(
        "app",
        "startup.completed",
        "Connector API initialized.",
        store=admin_store,
        monitoring_enabled=int(adapter is not None),
        database_enabled=int(source_database is not None),
        configuration_failed=int(bool(configuration_error)),
    )

    @app.middleware("http")
    async def correlation_id_middleware(
        request: Request,
        call_next: Callable,
    ):
        supplied = request.headers.get("X-Correlation-ID")
        correlation_id = supplied if supplied and len(supplied) <= 128 else str(uuid.uuid4())
        request.state.correlation_id = correlation_id
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        return response

    @app.exception_handler(ConnectorError)
    async def connector_error_handler(request: Request, exc: ConnectorError) -> JSONResponse:
        log_failure("api", "operation.failed", exc, http_status=exc.status_code)
        headers: dict[str, str] = {}
        if exc.status_code == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if exc.retry_after_seconds is not None:
            headers["Retry-After"] = str(exc.retry_after_seconds)
        return JSONResponse(
            status_code=exc.status_code,
            headers=headers,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "correlation_id": request.state.correlation_id,
                    "retry_after_seconds": exc.retry_after_seconds,
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        _: RequestValidationError,
    ) -> JSONResponse:
        log_event(
            "api",
            "request.invalid",
            "Request validation failed; parameters were not logged.",
            level=logging.WARNING,
        )
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "The request parameters are invalid",
                    "correlation_id": request.state.correlation_id,
                    "retry_after_seconds": None,
                }
            },
        )

    def current_principal(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None,
            Depends(bearer_scheme),
        ],
    ) -> Principal:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise AuthenticationError("A Bearer access token is required")
        return auth_service.authenticate(credentials.credentials)

    def require_adapter() -> MonitoringAdapter:
        if configuration_error:
            raise IntegrationUnavailableError(configuration_error)
        if adapter is None:
            log_event(
                "observium",
                "configuration.not_active",
                "Monitoring is not active in this running API. Configure Observium and "
                "restart after saving; a successful UI test alone does not activate the API.",
                level=logging.ERROR,
            )
            raise IntegrationUnavailableError("Observium integration is not configured")
        return adapter

    def require_source_database() -> SourceDatabase:
        if configuration_error:
            raise IntegrationUnavailableError(configuration_error)
        if source_database is None:
            log_event(
                "database",
                "configuration.not_active",
                "An operational database is not active in this API. Select the database "
                "connection and restart after saving.",
                level=logging.ERROR,
            )
            raise IntegrationUnavailableError("NetTool source database is not configured")
        return source_database

    def share_source_key() -> str | None:
        if active_share_source is None:
            return None
        name = environment_settings.source_database_profile or admin_store.get("source").get("name")
        current = repository.get_source_database_profile(name) if name else None
        try:
            if current is not None and current.enabled and (
                source_fingerprint(current) == active_share_source
            ):
                return active_share_source
        except ValueError as exc:
            log_failure("database", "peer.invalid_source_mapping", exc)
        raise IntegrationUnavailableError("The partner API source changed; restart the service")

    def authorize(
        request: Request,
        principal: Principal,
        scope: str,
        resource_id: str | None = None,
    ) -> set[str] | None:
        try:
            return repository.authorize(
                client_id=principal.client_id,
                partner_id=principal.partner_id,
                token_scopes=principal.scopes,
                required_scope=scope,
                resource_id=resource_id,
            )
        except ConnectorError:
            repository.record_audit(
                partner_id=principal.partner_id,
                client_id=principal.client_id,
                operation=scope,
                resource_summary=resource_id,
                outcome="denied",
                correlation_id=request.state.correlation_id,
            )
            raise

    def audit_success(
        request: Request,
        principal: Principal,
        scope: str,
        resource_id: str | None = None,
    ) -> None:
        repository.record_audit(
            partner_id=principal.partner_id,
            client_id=principal.client_id,
            operation=scope,
            resource_summary=resource_id,
            outcome="success",
            correlation_id=request.state.correlation_id,
        )

    @app.post(
        "/oauth/token",
        response_model=TokenResponse,
        responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse}},
    )
    async def issue_token(
        request: Request,
        grant_type: Annotated[str, Form()],
        scope: Annotated[str, Form()] = "",
        client_id: Annotated[str | None, Form()] = None,
        client_secret: Annotated[str | None, Form()] = None,
    ) -> TokenResponse:
        if grant_type != "client_credentials":
            raise ConnectorError(
                400,
                "unsupported_grant_type",
                "Only client_credentials is supported",
            )
        resolved_client_id, resolved_client_secret = _client_credentials(
            request,
            client_id,
            client_secret,
        )
        token, expires_in, granted_scopes = auth_service.issue_token(
            client_id=resolved_client_id,
            client_secret=resolved_client_secret,
            requested_scopes=set(scope.split()),
        )
        return TokenResponse(
            access_token=token,
            expires_in=expires_in,
            scope=" ".join(sorted(granted_scopes)),
        )

    @app.get("/health/live")
    async def liveness() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def readiness() -> dict[str, str]:
        if configuration_error:
            raise IntegrationUnavailableError(configuration_error)
        identity = repository.get_connector_identity()
        if identity is None or not identity.enabled or adapter is None:
            raise IntegrationUnavailableError("Connector setup is incomplete")
        await adapter.health_check()
        return {"status": "ready"}

    @app.get("/v1/capabilities", response_model=CapabilitySet)
    async def capabilities(
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
    ) -> CapabilitySet:
        scope = "observium:devices:read"
        authorize(request, principal, scope)
        result = await monitoring.capabilities()
        audit_success(request, principal, scope)
        return result

    @app.get("/v1/devices", response_model=Page[Device])
    async def list_devices(
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
        page_size: Annotated[int, Query(ge=1)] = min(50, settings.max_page_size),
        cursor: str | None = None,
    ) -> Page[Device]:
        scope = "observium:devices:read"
        allowed_ids = authorize(request, principal, scope)
        bounded_page_size = min(page_size, settings.max_page_size)
        page = (
            cursor_codec.decode(cursor, partner_id=principal.partner_id, route="devices")
            if cursor
            else 1
        )
        result = await monitoring.list_devices(page=page, page_size=bounded_page_size)
        next_cursor = (
            cursor_codec.encode(
                partner_id=principal.partner_id,
                route="devices",
                page=int(result.next_cursor),
            )
            if result.next_cursor
            else None
        )
        items = (
            result.items
            if allowed_ids is None
            else [item for item in result.items if item.id in allowed_ids]
        )
        audit_success(request, principal, scope)
        return Page(items=items, next_cursor=next_cursor)

    @app.get("/v1/devices/{device_id}", response_model=Device)
    async def get_device(
        device_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
    ) -> Device:
        scope = "observium:devices:read"
        try:
            authorize(request, principal, scope, device_id)
        except ConnectorError:
            raise ResourceNotFoundError() from None
        result = await monitoring.get_device(device_id)
        audit_success(request, principal, scope, device_id)
        return result

    @app.get("/v1/interfaces", response_model=Page[Interface])
    async def list_interfaces(
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
        page_size: Annotated[int, Query(ge=1)] = min(50, settings.max_page_size),
        cursor: str | None = None,
    ) -> Page[Interface]:
        scope = "observium:interfaces:read"
        allowed_ids = authorize(request, principal, scope)
        bounded_page_size = min(page_size, settings.max_page_size)
        page = (
            cursor_codec.decode(cursor, partner_id=principal.partner_id, route="interfaces")
            if cursor
            else 1
        )
        result = await monitoring.list_interfaces(page=page, page_size=bounded_page_size)
        next_cursor = (
            cursor_codec.encode(
                partner_id=principal.partner_id,
                route="interfaces",
                page=int(result.next_cursor),
            )
            if result.next_cursor
            else None
        )
        items = (
            result.items
            if allowed_ids is None
            else [item for item in result.items if item.id in allowed_ids]
        )
        audit_success(request, principal, scope)
        return Page(items=items, next_cursor=next_cursor)

    @app.get("/v1/interfaces/{interface_id}", response_model=Interface)
    async def get_interface(
        interface_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
    ) -> Interface:
        scope = "observium:interfaces:read"
        try:
            authorize(request, principal, scope, interface_id)
        except ConnectorError:
            raise ResourceNotFoundError() from None
        result = await monitoring.get_interface(interface_id)
        audit_success(request, principal, scope, interface_id)
        return result

    @app.get("/v1/alarms", response_model=Page[Alarm])
    async def list_alarms(
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
        page_size: Annotated[int, Query(ge=1)] = min(50, settings.max_page_size),
        cursor: str | None = None,
    ) -> Page[Alarm]:
        scope = "observium:alarms:read"
        allowed_ids = authorize(request, principal, scope)
        bounded_page_size = min(page_size, settings.max_page_size)
        page = (
            cursor_codec.decode(cursor, partner_id=principal.partner_id, route="alarms")
            if cursor
            else 1
        )
        result = await monitoring.list_alarms(page=page, page_size=bounded_page_size)
        next_cursor = (
            cursor_codec.encode(
                partner_id=principal.partner_id,
                route="alarms",
                page=int(result.next_cursor),
            )
            if result.next_cursor
            else None
        )
        items = (
            result.items
            if allowed_ids is None
            else [item for item in result.items if item.id in allowed_ids]
        )
        audit_success(request, principal, scope)
        return Page(items=items, next_cursor=next_cursor)

    @app.get("/v1/metrics", response_model=MetricSeries)
    async def query_metrics(
        request: Request,
        resource_id: str,
        metric: str,
        start: datetime,
        end: datetime,
        step_seconds: Annotated[int, Query(ge=1)],
        principal: Annotated[Principal, Depends(current_principal)],
        monitoring: Annotated[MonitoringAdapter, Depends(require_adapter)],
    ) -> MetricSeries:
        scope = "observium:metrics:read"
        try:
            authorize(request, principal, scope, resource_id)
        except ConnectorError:
            raise ResourceNotFoundError() from None
        duration = int((end - start).total_seconds())
        if duration <= 0 or duration > settings.max_metric_range_seconds:
            raise ConnectorError(400, "invalid_metric_range", "The metric time range is invalid")
        if duration // step_seconds + 1 > settings.max_metric_points:
            raise ConnectorError(400, "too_many_metric_points", "The metric query is too large")
        result = await monitoring.query_metrics(
            resource_id=resource_id,
            metric=metric,
            start=start,
            end=end,
            step_seconds=step_seconds,
        )
        audit_success(request, principal, scope, resource_id)
        return result

    async def read_shared_circuit(
        circuit_id: str,
        request: Request,
        principal: Principal,
        source: SourceDatabase,
        *,
        path_only: bool,
    ) -> CircuitDetails | CircuitPath:
        scope = "circuits:read"
        allowed_circuit_ids = authorize(request, principal, scope)

        def hide_unavailable_circuit() -> None:
            repository.record_audit(
                partner_id=principal.partner_id,
                client_id=principal.client_id,
                operation=scope,
                resource_summary=circuit_id,
                outcome="denied",
                correlation_id=request.state.correlation_id,
            )
            raise ResourceNotFoundError()

        if allowed_circuit_ids is not None and circuit_id not in allowed_circuit_ids:
            hide_unavailable_circuit()
        source_circuit_id = repository.source_resource_id(
            circuit_id,
            "nettool",
            "circuit",
        )
        if source_circuit_id is None:
            hide_unavailable_circuit()
        assert source_circuit_id is not None
        source_key = share_source_key()

        def share_visibility() -> str | None:
            visibility = repository.circuit_share_visibility(
                partner_id=principal.partner_id, source_circuit_id=source_circuit_id,
                source_key=source_key, require_source_key=True,
            )
            if visibility is None and source_key is not None and settings.legacy_hosted_enabled:
                return repository.circuit_share_visibility(
                    partner_id=principal.partner_id, source_circuit_id=source_circuit_id,
                    require_source_key=True,
                )
            return visibility

        visibility = share_visibility()
        permitted = {"endpoints", "sfn_path", "full_shared_path"}
        if not path_only:
            permitted |= {"summary", "metrics"}
        if visibility not in permitted:
            hide_unavailable_circuit()
        assert visibility is not None
        reader = CircuitReader(repository, source, adapter)
        try:
            reader.require_view(visibility)
            circuit = await reader.one("circuits", source_circuit_id)
            if circuit is None:
                raise ResourceNotFoundError()
            result: CircuitPath | CircuitDetails
            if path_only:
                result = await reader.path(
                    circuit_id,
                    circuit,
                    "endpoints"
                    if visibility == "endpoints"
                    else ("sfn_path" if visibility == "sfn_path" else "full_shared_path"),
                )
            else:
                result = await reader.details(circuit_id, circuit, visibility)
        except ConnectorError as exc:
            repository.record_audit(
                partner_id=principal.partner_id,
                client_id=principal.client_id,
                operation=scope,
                resource_summary=circuit_id,
                outcome="denied" if exc.status_code == 404 else "error",
                correlation_id=request.state.correlation_id,
            )
            raise
        except ValidationError as exc:
            repository.record_audit(
                partner_id=principal.partner_id,
                client_id=principal.client_id,
                operation=scope,
                resource_summary=circuit_id,
                outcome="error",
                correlation_id=request.state.correlation_id,
            )
            raise UpstreamResponseError(
                "Source circuit data does not match the OCP contract"
            ) from exc
        allowed_circuit_ids = authorize(request, principal, scope)
        if allowed_circuit_ids is not None and circuit_id not in allowed_circuit_ids:
            hide_unavailable_circuit()
        share_source_key()
        if share_visibility() != visibility:
            hide_unavailable_circuit()
        audit_success(request, principal, scope, circuit_id)
        return result

    @app.get("/v1/circuits", response_model=Page[CircuitSummary])
    async def list_circuits(
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        page_size: Annotated[int, Query(ge=1)] = min(50, settings.max_page_size),
        cursor: Annotated[str | None, Query(max_length=1024)] = None,
    ) -> Page[CircuitSummary]:
        scope = "circuits:read"
        allowed = authorize(request, principal, scope)
        source_key = share_source_key()
        size = min(page_size, settings.max_page_size, 100)
        route = f"shared-circuits:{size}"
        page = (
            cursor_codec.decode(cursor, partner_id=principal.partner_id, route=route)
            if cursor else 1
        )
        shares = repository.list_shared_circuit_ids(
            principal.partner_id, allowed, limit=size + 1, offset=(page - 1) * size,
            source_key=source_key,
        )
        items = []
        if shares:
            source = require_source_database()
            reader = CircuitReader(repository, source, None)
            reader.require_view("summary")
            try:
                rows = await run_in_threadpool(
                    source.fetch_by_ids, "circuits", [source_id for source_id, _ in shares[:size]],
                )
                indexed = {str(row["source_id"]): row for row in rows}
                if len(indexed) != len(rows):
                    raise UpstreamResponseError("A source circuit ID resolves to multiple records")
                allowed = authorize(request, principal, scope)
                share_source_key()
                for source_id, public_id in shares[:size]:
                    row = indexed.get(source_id)
                    if row is None or (allowed is not None and public_id not in allowed):
                        continue
                    if not repository.circuit_share_visibility(
                        partner_id=principal.partner_id, source_circuit_id=source_id,
                        source_key=source_key, require_source_key=True,
                    ):
                        continue
                    items.append(CircuitSummary(
                        id=public_id,
                        name=None if row["name"] is None else str(row["name"])[:512],
                        description=(
                            None if row.get("description") is None
                            else str(row["description"])[:1000]
                        ),
                    ))
            except (SourceDatabaseError, ConfigurationError, ValidationError) as exc:
                log_failure("database", "peer.circuit_catalog_failed", exc)
                raise IntegrationUnavailableError("Shared circuits could not be read") from exc
        next_cursor = (
            cursor_codec.encode(partner_id=principal.partner_id, route=route, page=page + 1)
            if len(shares) > size else None
        )
        audit_success(request, principal, scope)
        return Page(items=items, next_cursor=next_cursor)

    @app.get("/v1/circuits/{circuit_id}", response_model=CircuitDetails)
    async def get_circuit(
        circuit_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        source: Annotated[SourceDatabase, Depends(require_source_database)],
    ) -> CircuitDetails:
        result = await read_shared_circuit(
            circuit_id,
            request,
            principal,
            source,
            path_only=False,
        )
        assert isinstance(result, CircuitDetails)
        return result

    @app.get("/v1/circuits/{circuit_id}/path", response_model=CircuitPath)
    async def get_circuit_path(
        circuit_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(current_principal)],
        source: Annotated[SourceDatabase, Depends(require_source_database)],
    ) -> CircuitPath:
        result = await read_shared_circuit(
            circuit_id,
            request,
            principal,
            source,
            path_only=True,
        )
        assert isinstance(result, CircuitPath)
        return result

    app.mount("/", admin_app)
    install_request_logging(app, admin_store)
    return app


def create_app_from_env() -> FastAPI:
    configure_logging()
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        log_failure("app", "environment.failed", exc)
        raise
    return create_app(
        settings,
        admin_base_url=os.getenv("OCP_ADMIN_BASE_URL"),
        connection_file=Path(os.getenv("OCP_PORTAL_CONNECTION_FILE", str(DEFAULT_CONNECTION_FILE))),
    )


def _client_credentials(
    request: Request,
    client_id: str | None,
    client_secret: str | None,
) -> tuple[str, str]:
    authorization = request.headers.get("Authorization")
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "basic" or not value:
            raise AuthenticationError()
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
            basic_id, separator, basic_secret = decoded.partition(":")
        except binascii.Error, UnicodeDecodeError:
            raise AuthenticationError() from None
        if not separator or not basic_id or not basic_secret:
            raise AuthenticationError()
        if client_id is not None or client_secret is not None:
            raise AuthenticationError("Use one client authentication method")
        return basic_id, basic_secret
    if not client_id or not client_secret:
        raise AuthenticationError()
    return client_id, client_secret
