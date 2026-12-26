"""Accès au web : adresses internes refusées, un délai par site, robots.txt respecté."""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
import time
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from . import VERSION

USER_AGENT = f"NidoJob/{VERSION} (outil personnel auto-heberge; +https://github.com/nidobyte-fr/hassio-addons)"
MAX_BYTES = 6_000_000
DELAY = float(os.environ.get("NIDOJOB_DELAY", "1.0"))
# Uniquement pour les tests automatiques, qui servent des pages sur 127.0.0.1.
ALLOW_PRIVATE = os.environ.get("NIDOJOB_ALLOW_PRIVATE") == "1"


class FetchError(Exception):
    """Erreur montrée telle quelle à l'utilisateur."""


class Stopped(FetchError):
    """Collecte arrêtée par l'utilisateur."""


class Protected(FetchError):
    """Site protégé contre la lecture automatique."""


def resolve_public(host: str, port: int) -> str:
    """Adresse IP publique d'un hôte. Refuse le réseau local et les adresses réservées."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as err:
        raise FetchError(f"Adresse introuvable : {host}") from err
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not ALLOW_PRIVATE:
        for address in addresses:
            ip = ipaddress.ip_address(address.split("%")[0])
            mapped = getattr(ip, "ipv4_mapped", None)
            if not (mapped or ip).is_global or ip.is_multicast:
                raise FetchError(f"{host} est une adresse du réseau local : elle est refusée")
    # IPv4 d'abord : beaucoup d'installations n'ont pas d'IPv6 dans les conteneurs.
    return sorted(addresses, key=lambda a: ":" in a)[0]


class _PublicBackend(httpcore.SyncBackend):
    """Résout puis se connecte à l'adresse vérifiée : pas de seconde résolution DNS possible."""

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = resolve_public(host, port)
        return super().connect_tcp(address, port, timeout, local_address, socket_options)

    def connect_unix_socket(self, *args, **kwargs):
        raise FetchError("Connexion refusée")


def _transport() -> httpx.HTTPTransport:
    transport = httpx.HTTPTransport(trust_env=False)
    transport._pool = httpcore.ConnectionPool(
        ssl_context=httpx.create_ssl_context(trust_env=False), max_connections=10, network_backend=_PublicBackend())
    return transport


class Robots:
    """robots.txt d'un site, pour l'agent générique (*), avec jokers."""

    def __init__(self, text: str):
        self.rules: list[tuple[int, bool, re.Pattern]] = []
        self.sitemaps: list[str] = []
        self.delay = 0.0
        agents: list[str] = []
        in_rules = False
        for line in text.splitlines():
            key, _, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "sitemap":
                self.sitemaps.append(value)
            elif key == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(value.lower())
            elif key in ("allow", "disallow", "crawl-delay"):
                in_rules = True
                if "*" not in agents:
                    continue
                if key == "crawl-delay":
                    try:
                        self.delay = min(float(value), 30)
                    except ValueError:
                        pass
                elif value:
                    end = value.endswith("$")
                    pattern = ".*".join(re.escape(p) for p in value.rstrip("$").split("*"))
                    self.rules.append((len(value), key == "allow", re.compile(pattern + ("$" if end else ""))))

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        hits = [(size, allow) for size, allow, pattern in self.rules if pattern.match(path)]
        return max(hits)[1] if hits else True


class Client:
    """Client HTTP d'un passage : garde robots.txt en mémoire et espace les requêtes par site."""

    _last: dict[str, float] = {}
    _lock = threading.Lock()

    def __init__(self, check_robots: bool = True, stopped=lambda: False, progress: Callable[[int, int | None], None] | None = None):
        # Appelé à chaque page de liste lue : (offres lues, total annoncé).
        self.progress = progress or (lambda _read, _total: None)
        self.stopped = stopped
        self.check_robots = check_robots
        self.robots: dict[str, Robots] = {}
        self.requests = 0
        self.http = httpx.Client(transport=_transport(), timeout=25, follow_redirects=False, trust_env=False,
                                 headers={"User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.6"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def _wait(self, host: str, delay: float) -> None:
        with self._lock:
            slot = max(time.monotonic(), self._last.get(host, 0) + delay)
            self._last[host] = slot
        time.sleep(max(0, slot - time.monotonic()))

    def robots_for(self, url: str) -> Robots:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            self.robots[origin] = Robots("")
            try:
                response = self._request("GET", origin + "/robots.txt", robots=False)
                if response.status_code == 200 and "<html" not in response.text[:500].lower():
                    self.robots[origin] = Robots(response.text)
            except FetchError:
                pass
        return self.robots[origin]

    def _request(self, method: str, url: str, robots: bool = True, **kwargs) -> httpx.Response:
        for _ in range(8):
            if self.stopped():
                raise Stopped("Collecte arrêtée")
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise FetchError("Seules les adresses http et https sont acceptées")
            delay = DELAY
            if robots and self.check_robots:
                rules = self.robots_for(url)
                if not rules.allows(url):
                    raise FetchError(f"{parts.hostname} interdit cette page aux robots (robots.txt)")
                delay = max(delay, rules.delay)
            self._wait(parts.netloc, delay)
            self.requests += 1
            try:
                with self.http.stream(method, url, **kwargs) as response:
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES * (8 if kwargs.get("headers", {}).get("Accept") else 1):
                            raise FetchError(f"Page trop volumineuse sur {parts.hostname}")
            except FetchError:
                raise
            except httpx.TimeoutException as err:
                raise FetchError(f"{parts.hostname} ne répond pas (délai dépassé)") from err
            except httpx.HTTPError as err:
                raise FetchError(f"Connexion impossible à {parts.hostname} ({type(err).__name__})") from err
            if response.is_redirect and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                if response.status_code in (301, 302, 303) and method != "GET":
                    method = "GET"
                    kwargs = {k: v for k, v in kwargs.items() if k == "headers"}
                # Les identifiants ne suivent jamais une redirection vers un autre site.
                if urlsplit(url).netloc != parts.netloc and "headers" in kwargs:
                    kwargs["headers"] = {k: v for k, v in kwargs["headers"].items() if k.lower() != "authorization"}
                continue
            headers = {k: v for k, v in response.headers.items()
                       if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
            return httpx.Response(response.status_code, headers=headers, content=body, request=httpx.Request(method, url))
        raise FetchError("Trop de redirections")

    def fetch(self, url: str, method: str = "GET", **kwargs) -> httpx.Response:
        response = self._request(method, url, **kwargs)
        host = urlsplit(url).hostname
        code = response.status_code
        if code in (401, 403, 429, 503):
            raise FetchError(f"{host} refuse la requête (code {code})")
        if code == 404:
            raise FetchError(f"Page introuvable sur {host} (code 404)")
        if code >= 400:
            raise FetchError(f"{host} répond par une erreur (code {code})")
        return response

    def json(self, url: str, method: str = "GET", **kwargs):
        kwargs["headers"] = {"Accept": "application/json", **kwargs.get("headers", {})}
        response = self.fetch(url, method, **kwargs)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as err:
            raise FetchError(f"Réponse inattendue de {urlsplit(url).hostname}") from err
