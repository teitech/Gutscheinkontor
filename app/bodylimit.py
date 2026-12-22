"""Begrenzt die Größe von Anfragen, bevor ein Formular eingelesen wird.

Ohne Grenze könnte jeder Besucher ohne Anmeldung sehr große Formulare schicken und so Speicher und
Platte des Servers füllen. Die drei Upload-Seiten prüfen Anmeldung und Größe selbst, bevor sie den
Inhalt lesen, und sind deshalb ausgenommen.
"""
from __future__ import annotations

import re

from starlette.responses import PlainTextResponse

MAX_FORM_BYTES = 1024 * 1024
UPLOAD_PATH_RE = re.compile(r"/data/import|/vouchers/\d+/(attachments|logo)")


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes: int = MAX_FORM_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or UPLOAD_PATH_RE.fullmatch(scope["path"]):
            await self.app(scope, receive, send)
            return

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared[:20]) > self.max_bytes:
            await self._reject(scope, receive, send)
            return

        # Ohne Längenangabe (chunked) zählt, was wirklich ankommt.
        received = 0
        started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge()
            return message

        async def tracked_send(message):
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _TooLarge:
            if started:
                raise
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send):
        response = PlainTextResponse(
            "Die Anfrage ist zu groß.", status_code=413, headers={"Connection": "close"}
        )
        await response(scope, receive, send)
