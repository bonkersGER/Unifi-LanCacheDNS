"""WebUI und JSON-API."""

from __future__ import annotations

import logging
import os
import secrets
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__, sync, tls, verify
from ..autoupdate import AutoUpdate
from ..config import HTTP_ALLOWED, ConfigError, Settings, SettingsStore, data_dir, is_rfc1918
from ..domains import CatalogError, CatalogLoader
from ..i18n import localize, t
from ..providers import PROVIDERS, CertificateError, Provider, ProviderError, connect
from .auth import COOKIE, SESSION_SECONDS, Auth

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def language(request: Request) -> str:
    return "de" if request.headers.get("X-Lang") == "de" else "en"


Lang = Annotated[str, Depends(language)]


def problem(request: Request, message: object, status: int) -> JSONResponse:
    return JSONResponse({"detail": localize(message, language(request))}, status)


class Login(BaseModel):
    password: str = Field(max_length=500)


class SettingsIn(BaseModel):
    provider: Literal["unifi", "adguard", "opnsense"] = "unifi"
    host: str = Field(max_length=300)
    user: str = Field(default="", max_length=300)
    secret: str = Field(default="", max_length=500)  # leer = unverändert
    site: str = Field(default="default", max_length=200)
    allow_http: bool = False
    lancache_ip: str = Field(max_length=50)
    record_ttl: int = 60
    auto_update: int | None = None  # fehlt = unverändert


class Target(BaseModel):
    action: Literal["add", "update", "remove"]
    services: list[str] = Field(max_length=500)
    force: bool = False


class Apply(Target):
    digest: str


class Confirm(BaseModel):
    fingerprint: str = Field(max_length=200)


class Names(BaseModel):
    services: list[str] = Field(max_length=500)


class Job:
    """Der laufende oder letzte Schreibvorgang. Es gibt immer nur einen."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.total = 0
        self.log: list[dict] = []
        self.skipped = 0
        self.error = ""

    def view(self) -> dict:
        failed = [e for e in self.log if e["error"]]
        return {
            "running": self.running,
            "total": self.total,
            "done": len(self.log) - len(failed),
            "failed": failed,
            "skipped": self.skipped,
            "error": self.error,
        }


def create_app(password: str) -> FastAPI:
    app = FastAPI(title="LanCache DNS Sync", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    auth = Auth(password)
    store = SettingsStore(data_dir())
    loader = CatalogLoader(data_dir())
    job = Job()
    app.state.updater = updater = AutoUpdate(store, loader, data_dir(), job.lock)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Zusätzlich zu SameSite=Strict: Fremde Seiten können diesen Header nicht setzen.
        if request.method not in ("GET", "HEAD") and request.headers.get("X-Requested-By") != "lcds":
            return problem(request, t("Request rejected"), 403)
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(ConfigError)
    @app.exception_handler(CatalogError)
    def bad_input(request: Request, exc: Exception) -> JSONResponse:
        return problem(request, exc.args[0], 422)

    @app.exception_handler(ProviderError)
    def server_error(request: Request, exc: Exception) -> JSONResponse:
        response = {"detail": localize(exc.args[0], language(request))}
        if isinstance(exc, CertificateError):
            response["certificate"] = certificate(exc)
        return JSONResponse(response, 502)

    def certificate(exc: CertificateError) -> dict:
        settings = store.load()
        return {
            "host": settings.host,
            "fingerprint": exc.seen,
            "expected": exc.expected,
            "from_env": "tls_fingerprint" in store.from_env(),
            "variable": settings.env_name("tls_fingerprint"),
        }

    @app.exception_handler(HTTPException)
    def refused(request: Request, exc: HTTPException) -> JSONResponse:
        return problem(request, exc.detail, exc.status_code)

    def session(request: Request) -> None:
        if not auth.valid(request.cookies.get(COOKIE)):
            raise HTTPException(401, t("Please log in"))

    signed_in = [Depends(session)]

    def engine(client: Provider, settings: Settings, force: bool = False) -> sync.Sync:
        return sync.prepare(
            client, loader.load(), data_dir(), settings.lancache_ip, settings.record_ttl, force=force
        )

    def configured() -> Settings:
        settings = store.load()
        settings.require(*settings.connection_fields, "lancache_ip")
        return settings

    def make_plan(client: Provider, settings: Settings, target: Target) -> tuple[sync.Sync, sync.Plan]:
        # Übernehmen fremder Einträge gibt es nur beim Einrichten, nie beim Löschen.
        current = engine(client, settings, target.force and target.action == "add")
        return current, current.plan(target.action, current.catalog.select(target.services))

    # --- Anmeldung ------------------------------------------------------

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response) -> dict:
        try:
            token = auth.login(body.password, request.client.host if request.client else "")
        except PermissionError as exc:
            raise HTTPException(429, exc.args[0]) from exc
        if not token:
            raise HTTPException(401, t("Wrong password"))
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response) -> dict:
        auth.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # --- Einstellungen --------------------------------------------------

    @app.get("/api/settings", dependencies=signed_in)
    def get_settings() -> dict:
        settings = store.load()
        view = asdict(settings)
        view["secret"] = ""  # Key und Passwort verlassen den Server nie
        return {
            "values": view,
            "secret_set": bool(settings.secret),
            "complete": all(getattr(settings, n) for n in (*settings.connection_fields, "lancache_ip")),
            "providers": [
                {
                    "name": p.name,
                    "title": p.title,
                    "has_ttl": p.has_ttl,
                    "http": p.name in HTTP_ALLOWED,
                    "from_env": sorted(store.from_env(p.name)),
                }
                for p in PROVIDERS.values()
            ],
            "ip_is_private": not settings.lancache_ip or is_rfc1918(settings.lancache_ip),
        }

    @app.put("/api/settings", dependencies=signed_in)
    def put_settings(body: SettingsIn) -> dict:
        if job.running or updater.busy:
            raise HTTPException(409, t("Another operation is still running"))
        changes = body.model_dump(exclude_none=True)
        current = store.load()
        new = store.preview(changes)
        moved = (new.provider, new.host) != (current.provider, current.host)
        if not body.secret.strip():
            del changes["secret"]
            # Sonst ließen sich die gespeicherten Zugangsdaten an eine fremde Adresse schicken.
            if moved and current.secret and current.host:
                raise HTTPException(422, t("New address: please enter the API key or password again"))
        if moved:
            changes["tls_fingerprint"] = ""  # gehört zur alten Adresse
        store.save(changes)
        updater.retry()
        return get_settings()

    @app.post("/api/certificate", dependencies=signed_in)
    def confirm_certificate(body: Confirm) -> dict:
        """Speichert den im WebUI bestätigten Fingerabdruck."""
        settings = store.load()
        settings.require("host")
        if "tls_fingerprint" in store.from_env():
            raise HTTPException(
                409,
                t(
                    "The fingerprint is set by {name} and can only be changed there",
                    name=settings.env_name("tls_fingerprint"),
                ),
            )
        try:
            seen = tls.read_fingerprint(settings.host)
        except OSError as exc:
            raise ProviderError(t("DNS server not reachable: {error}", error=str(exc)), fatal=True) from exc
        # Nur speichern, was auch angezeigt wurde.
        if seen != tls.parse_fingerprint(body.fingerprint):
            raise HTTPException(409, t("The certificate has changed again. Please check the new fingerprint."))
        store.save({"tls_fingerprint": seen})
        updater.retry()
        return {"ok": True}

    # --- Einträge -------------------------------------------------------

    @app.get("/api/overview", dependencies=signed_in)
    def overview(lang: Lang, refresh: bool = False) -> dict:
        catalog = loader.load(refresh)
        result: dict = {"source": catalog.source, "loaded_at": catalog.loaded_at, "server": None, "error": "", "certificate": None}
        rows = {
            s.name: {"name": s.name, "title": s.title, "domains": s.domains, "total": len(s.domains), "state": "unknown"}
            for s in catalog.services
        }
        try:
            settings = configured()
            with connect(settings) as client:
                result["server"] = {"title": client.title, "effect": client.effect, **client.check()}
                for status in engine(client, settings).status():
                    row = rows.setdefault(status.name, {"domains": []})
                    row.update(asdict(status), state=status.state)
        except (ProviderError, ConfigError) as exc:
            result["error"] = localize(exc.args[0], lang)
            if isinstance(exc, CertificateError):
                result["certificate"] = certificate(exc)
        try:
            hours = store.load().auto_update
        except ConfigError:  # steht schon in result["error"]
            hours = 0
        return {**result, "auto": localize(updater.view(hours), lang), "services": list(rows.values())}

    @app.post("/api/plan", dependencies=signed_in)
    def plan(body: Target) -> dict:
        settings = configured()
        with connect(settings) as client:
            _, found = make_plan(client, settings, body)
        return {
            "digest": found.digest,
            "pending": found.pending,
            "actions": [asdict(a) for a in found.actions],
            "conflicts": [asdict(c) for c in found.conflicts],
        }

    @app.post("/api/apply", dependencies=signed_in)
    def apply(body: Apply, lang: Lang) -> dict:
        settings = configured()
        if not job.lock.acquire(blocking=False):
            raise HTTPException(409, t("Another operation is still running"))
        client = None
        try:
            client = connect(settings)
            current, found = make_plan(client, settings, body)
            if found.digest != body.digest:
                raise HTTPException(409, t("The records on the DNS server have changed. Please reload the preview."))
            job.running, job.total, job.log, job.skipped, job.error = True, len(found.actions), [], 0, ""
            threading.Thread(target=run_job, args=(client, current, found), daemon=True).start()
        except BaseException:
            job.running = False
            if client:
                client.close()
            job.lock.release()
            raise
        return localize(job.view(), lang)

    def run_job(client: Provider, current: sync.Sync, found: sync.Plan) -> None:
        def progress(action: sync.Action, error: str | None) -> None:
            job.log.append({"kind": action.kind, "domain": action.domain, "error": error or ""})

        try:
            result = sync.apply(found, client, current.state, current.ip, current.ttl, progress)
            job.skipped = result.skipped
            if result.commit_error:
                job.error = t("The records are saved but not active yet: {error}", error=result.commit_error)
        except Exception as exc:
            log.exception("Operation aborted")
            job.error = t("Operation aborted: {error}", error=type(exc).__name__)
        finally:
            client.close()
            job.running = False
            job.lock.release()

    @app.get("/api/job", dependencies=signed_in)
    def job_state(lang: Lang) -> dict:
        return localize(job.view(), lang)

    @app.post("/api/verify", dependencies=signed_in)
    def check(body: Names, lang: Lang) -> dict:
        settings = configured()
        services = [s for s in loader.load().services if s.name in set(body.services)]
        cache_ok, note = verify.check_cache(settings.lancache_ip)
        try:
            checks = verify.check_domains(
                settings.dns_host, [d for s in services for d in s.domains], settings.lancache_ip
            )
        except OSError as exc:
            raise HTTPException(502, t("Cannot resolve the DNS server {host}", host=settings.dns_host)) from exc
        result = {
            "cache": {"ok": cache_ok, "note": note, "ip": settings.lancache_ip},
            "total": len(checks),
            "failed": [asdict(c) for c in checks if not c.ok],
            "ipv6": [c.domain for c in checks if c.ipv6],
        }
        return localize(result, lang)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def serve(listen: str, port: int) -> int:
    password = os.environ.get("UI_PASSWORD", "").strip()
    if not password:
        password = secrets.token_urlsafe(9)
        log.warning("UI_PASSWORD is not set. Password until the next start: %s", password)
    SettingsStore(data_dir()).load()  # ungültige Einstellungen sofort melden
    log.info("Web UI on port %d", port)
    app = create_app(password)
    app.state.updater.start()
    uvicorn.run(app, host=listen, port=port, log_level="warning")
    return 0
