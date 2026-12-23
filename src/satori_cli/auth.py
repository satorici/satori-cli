from typing import Generator

from httpx2 import Auth, Request, Response

from .config import config
from .exceptions import AuthError


def get_token() -> str:
    if token := config.get("token"):
        return token

    raise AuthError("Not logged in. Run: satori login (or set SATORI_TOKEN)")


class SatoriAuth(Auth):
    def auth_flow(self, request: Request) -> Generator[Request, Response, None]:
        request.headers["Authorization"] = f"Bearer {get_token()}"
        if organization := config.get("organization"):
            request.headers["X-Satori-Organization"] = str(organization)
        yield request
