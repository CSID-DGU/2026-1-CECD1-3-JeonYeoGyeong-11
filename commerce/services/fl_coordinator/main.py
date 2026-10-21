"""C: coordinator HTTP app for synthetic and protected rounds. Health only until it is configured.

Routes and status codes are documented in this service's README; the invariants are
interfaces.md §6 and §8. Without REGISTRY_DIR/AUTH_FILE/ROUND_STATE_DIR the app keeps
the scaffold behaviour (health only). FL_MODE picks one round kind per process: protected
(D0026, the default) adds the key and peers routes; synthetic_plaintext takes npz deltas.

A missing or invalid token gets 401 with `WWW-Authenticate: Bearer` and a contract_error.v1
UNAUTHENTICATED body (D0031, OQ13). Oversize transfers get 413 with a SCHEMA_INVALID body,
the closest code in the v1 enum.
Request bodies, tokens and tensors are never logged or echoed in an error.

FL_AUTO_COHORT=true (protected only, default false) runs scheduler.AutoCohort every
FL_AUTO_STEP_SECONDS (default 5) while the app is up (D0029). Its log line has counts only.
FL_AUTO_JOIN_SECONDS and FL_AUTO_GAP_SECONDS (default 60 each) set its join window and the gap
after a round; a long daily window lets stores open at different hours meet in one round, as long
as their apps are up when the window closes (the cohort is who is present then).
FL_AUTO_DEADLINE_SECONDS (default: RoundSettings, 600) is when such a round gives up on a store
that vanished after the cohort was fixed; normal training ends long before it.
FL_AUTO_RESEND_SECONDS (default none) is D0035's T: each stage of a protected round waits T and
asks the missing stores three times more, so a stage lasts at most 4T; without
FL_AUTO_DEADLINE_SECONDS the deadline is then 8T.
FL_AUTO_COHORT_FROM=window (default present) makes the cohort every store that asked during the
window, so stores need not be up at the same moment (D0034).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
from dataclasses import dataclass, replace
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from commerce.packages.contracts.errors import ContractError
from commerce.services.fl_coordinator.auth import SellerAuth
from commerce.services.fl_coordinator.npz_payload import MAX_PAYLOAD_BYTES, PayloadTooLarge
from commerce.services.fl_coordinator.round_core import ARCHITECTURE_OF_VARIANT, SAFE_ID, ModelRegistry, check_variant
from commerce.services.fl_coordinator.scheduler import AutoCohort, AutoSettings
from commerce.services.fl_coordinator.service import MODES, Coordinator, RoundLedger, RoundSettings

MAX_ENVELOPE_BYTES = 1024 * 1024
_STATUS = {
    "UNAUTHENTICATED": 401, "FORBIDDEN": 403, "NOT_FOUND": 404,
    "SCHEMA_INVALID": 422, "UNKNOWN_FIELD": 422, "MISSING_REQUIRED_FIELD": 422, "INVALID_TYPE": 422,
    "INVALID_ENUM_VALUE": 422, "VERSION_MISMATCH": 422,
}  # every other code is a state, duplicate or manifest conflict: 409


@dataclass(frozen=True)
class CoordinatorSettings:
    registry_dir: Path
    auth_file: Path
    round_state_dir: Path
    mode: str = "protected"
    model_variant: str | None = None  # FL_MODEL_VARIANT; when set, the registry must hold that variant
    auto_cohort: bool = False  # FL_AUTO_COHORT (D0029)
    auto_step_seconds: float = 5.0  # FL_AUTO_STEP_SECONDS
    auto_join_seconds: float = 60.0  # FL_AUTO_JOIN_SECONDS
    auto_gap_seconds: float = 60.0  # FL_AUTO_GAP_SECONDS
    auto_deadline_seconds: int | None = None  # FL_AUTO_DEADLINE_SECONDS; None keeps RoundSettings' deadline
    auto_cohort_from: str = "present"  # FL_AUTO_COHORT_FROM: present, or window (D0034)
    auto_resend_seconds: int | None = None  # FL_AUTO_RESEND_SECONDS (D0035 T); None: the deadline alone

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError("Unknown FL mode")
        if self.auto_cohort and self.mode != "protected":
            raise ValueError("FL_AUTO_COHORT runs protected rounds only")
        if not (math.isfinite(self.auto_step_seconds) and self.auto_step_seconds > 0):
            raise ValueError("FL_AUTO_STEP_SECONDS must be a positive number")
        if not all(math.isfinite(s) and s >= 0 for s in (self.auto_join_seconds, self.auto_gap_seconds)):
            # an infinite gap would never open a second round
            raise ValueError("FL_AUTO_JOIN_SECONDS and FL_AUTO_GAP_SECONDS must be finite and not negative")
        if self.auto_deadline_seconds is not None and not (isinstance(self.auto_deadline_seconds, int)
                                                        and self.auto_deadline_seconds > 0):
            raise ValueError("FL_AUTO_DEADLINE_SECONDS must be a positive whole number of seconds")
        if self.auto_resend_seconds is not None and not (type(self.auto_resend_seconds) is int
                                                         and self.auto_resend_seconds > 0):
            raise ValueError("FL_AUTO_RESEND_SECONDS must be a positive whole number of seconds")
        if self.auto_cohort_from not in ("present", "window"):
            raise ValueError("FL_AUTO_COHORT_FROM must be present or window")
        if self.model_variant is not None and self.model_variant not in ARCHITECTURE_OF_VARIANT:
            raise ValueError("Unknown model variant")
        if self.registry_dir.exists() and not self.registry_dir.is_dir():
            raise ValueError("REGISTRY_DIR must be a directory")
        if self.round_state_dir.exists() and not self.round_state_dir.is_dir():
            raise ValueError("ROUND_STATE_DIR must be a directory")
        if self.auth_file.is_dir():
            raise ValueError("AUTH_FILE must be a file")


def settings_from_env() -> CoordinatorSettings | None:
    registry_dir = os.environ.get("REGISTRY_DIR")
    auth_file = os.environ.get("AUTH_FILE")
    round_state_dir = os.environ.get("ROUND_STATE_DIR")
    if not (registry_dir or auth_file or round_state_dir):
        return None
    if not (registry_dir and auth_file and round_state_dir):
        raise ValueError("REGISTRY_DIR, AUTH_FILE and ROUND_STATE_DIR are set together")
    auto = os.environ.get("FL_AUTO_COHORT", "false").lower()
    if auto not in ("true", "false"):
        raise ValueError("FL_AUTO_COHORT must be true or false")
    return CoordinatorSettings(Path(registry_dir), Path(auth_file), Path(round_state_dir),
                               os.environ.get("FL_MODE", "protected"), os.environ.get("FL_MODEL_VARIANT") or None,
                               auto_cohort=auto == "true",
                               auto_step_seconds=float(os.environ.get("FL_AUTO_STEP_SECONDS", "5")),
                               auto_join_seconds=float(os.environ.get("FL_AUTO_JOIN_SECONDS", "60")),
                               auto_gap_seconds=float(os.environ.get("FL_AUTO_GAP_SECONDS", "60")),
                               auto_deadline_seconds=int(deadline) if (deadline := os.environ.get(
                                   "FL_AUTO_DEADLINE_SECONDS")) else None,
                               auto_cohort_from=os.environ.get("FL_AUTO_COHORT_FROM", "present"),
                               auto_resend_seconds=int(resend) if (resend := os.environ.get(
                                   "FL_AUTO_RESEND_SECONDS")) else None)


class _TooLarge(Exception):
    pass


def _error(code: str, status: int | None = None) -> JSONResponse:
    return JSONResponse(ContractError(code).to_payload(), status_code=status or _STATUS.get(code, 409))


def _reject_constant(_token: str):
    raise ValueError("NaN and Infinity are not JSON")


async def _read_capped(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _TooLarge()
    chunks, total = [], 0
    async for chunk in request.stream():  # the limit applies while receiving, not only at the end
        total += len(chunk)
        if total > limit:
            raise _TooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_id(value: str) -> str:
    if not SAFE_ID.fullmatch(value):
        raise ContractError("NOT_FOUND")
    return value


_log = logging.getLogger("fl_coordinator.auto")


async def _auto_loop(auto: AutoCohort, seconds: float) -> None:
    last = None
    while True:
        try:
            outcome = await asyncio.to_thread(auto.step)
        except ContractError as exc:
            outcome = "error:%s" % exc.code
        except Exception as exc:  # one failed step (a registry read, say) must not stop the loop
            outcome = "error:%s" % type(exc).__name__  # the type only: a message may name a path or seller
        if outcome != last:  # counts only, never a seller ID
            _log.info("auto cohort: %s", outcome)
            last = outcome
        await asyncio.sleep(seconds)


def create_app(settings: CoordinatorSettings | None = None, *, now=None,
               auto_settings: AutoSettings | None = None, round_settings: RoundSettings = RoundSettings()) -> FastAPI:
    holder: dict = {}

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        task = None
        if "auto" in holder:
            task = asyncio.create_task(_auto_loop(holder["auto"], settings.auto_step_seconds))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="FL coordinator", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def _validation(_request, _exc):  # never echo the input
        return _error("SCHEMA_INVALID")

    @app.exception_handler(StarletteHTTPException)
    async def _no_route(_request, exc: StarletteHTTPException):  # unknown path or method: same error shape
        return _error("NOT_FOUND", exc.status_code)

    @app.exception_handler(ContractError)
    async def _contract(_request, exc: ContractError):
        return _error(exc.code)

    @app.exception_handler(PayloadTooLarge)
    @app.exception_handler(_TooLarge)
    async def _too_large(_request, _exc):
        return _error("SCHEMA_INVALID", 413)

    if settings is None:
        @app.get("/healthz")
        def healthz():
            return {"service": "coordinator", "status": "unconfigured", "ready": False}
        return app

    kwargs = {} if now is None else {"now": now}
    registry = ModelRegistry(settings.registry_dir)
    latest = registry.latest()
    if settings.model_variant is not None and latest is not None:
        try:
            check_variant(registry.manifest(latest["model_version"]), settings.model_variant)
        except ContractError:
            raise ValueError("REGISTRY_DIR holds another variant's releases than FL_MODEL_VARIANT") from None
    coordinator = Coordinator(registry, RoundLedger(settings.round_state_dir), mode=settings.mode, **kwargs)
    sellers = SellerAuth(settings.auth_file)
    app.state.coordinator = coordinator  # the operator side (open_round) stays in-process
    app.state.auto = None
    if settings.auto_cohort:  # D0029; off by default, so rounds open only when an operator opens them
        auto_settings = auto_settings or AutoSettings(join_seconds=settings.auto_join_seconds,
                                                      gap_seconds=settings.auto_gap_seconds,
                                                      cohort_from=settings.auto_cohort_from)
        if settings.auto_resend_seconds is not None:  # D0035: each stage waits T and asks three times more
            round_settings = replace(round_settings, resend_seconds=settings.auto_resend_seconds,
                                     deadline_seconds=8 * settings.auto_resend_seconds)  # two stages of 4T
        if settings.auto_deadline_seconds is not None:  # e.g. an hour after a morning join window (OQ11)
            round_settings = replace(round_settings, deadline_seconds=settings.auto_deadline_seconds)
        app.state.auto = holder["auto"] = AutoCohort(coordinator, round_settings, auto_settings)

    @app.middleware("http")
    async def _authenticate(request: Request, call_next):
        if request.url.path != "/healthz":
            seller = sellers.seller_for(request.headers.get("authorization"))
            if seller is None:
                response = _error("UNAUTHENTICATED")  # D0031: the token is never echoed
                response.headers["WWW-Authenticate"] = "Bearer"
                return response
            request.state.seller = seller
        return await call_next(request)

    @app.get("/healthz")
    def healthz():
        return {"service": "coordinator", "status": settings.mode, "ready": coordinator.registry.latest() is not None}

    @app.get("/rounds/current")
    async def current_round(request: Request):
        config = coordinator.current_config(request.state.seller)
        return Response(status_code=204) if config is None else JSONResponse(config)

    @app.get("/models/latest")
    async def latest_model():
        descriptor = coordinator.registry.latest()
        if descriptor is None:
            raise ContractError("NOT_FOUND")
        return JSONResponse(descriptor)

    @app.get("/models/{model_version}/manifest")
    async def model_manifest(model_version: str):
        return JSONResponse(coordinator.registry.manifest(_safe_id(model_version)))

    @app.get("/models/{model_version}/weights")
    async def model_weights(model_version: str):
        return Response(coordinator.registry.weights(_safe_id(model_version)), media_type="application/octet-stream")

    async def _json_body(request: Request):
        body = await _read_capped(request, MAX_ENVELOPE_BYTES)
        try:
            return json.loads(body, parse_constant=_reject_constant)
        except ValueError:
            raise ContractError("SCHEMA_INVALID") from None

    @app.post("/rounds/{round_id}/keys")
    async def register_key(round_id: str, request: Request):
        peers = coordinator.register_key(request.state.seller, _safe_id(round_id), await _json_body(request))
        return Response(status_code=202) if peers is None else JSONResponse(peers)

    @app.get("/rounds/{round_id}/peers")
    async def peers(round_id: str, request: Request):
        message = coordinator.peers(request.state.seller, _safe_id(round_id))
        return Response(status_code=204) if message is None else JSONResponse(message)

    @app.post("/rounds/{round_id}/submissions")
    async def declare(round_id: str, request: Request):
        coordinator.declare(request.state.seller, _safe_id(round_id), await _json_body(request))
        return Response(status_code=201, headers={"Location": "/rounds/%s/submissions/delta" % round_id})

    @app.put("/rounds/{round_id}/submissions/delta")
    async def upload(round_id: str, request: Request):
        payload = await _read_capped(request, MAX_PAYLOAD_BYTES)
        return JSONResponse(coordinator.upload(request.state.seller, _safe_id(round_id), payload), status_code=202)

    @app.get("/rounds/{round_id}/result")
    async def result(round_id: str, request: Request):
        return JSONResponse(coordinator.result(request.state.seller, _safe_id(round_id)))

    return app


app = create_app(settings_from_env())
