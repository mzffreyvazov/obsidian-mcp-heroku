class TokenAuthMiddleware:
    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        self.prefix = f"/mcp/{token}"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token:
            path = scope.get("path", "")
            auth = ""
            for k, v in scope.get("headers", []):
                if k.lower() == b"authorization":
                    auth = v.decode("latin-1")
                    break

            if path == self.prefix or path.startswith(self.prefix + "/"):
                new_path = "/mcp" + path[len(self.prefix):]
                scope = dict(scope, path=new_path, raw_path=new_path.encode("utf-8"))
            elif auth != f"Bearer {self.token}":
                body = b'{"error":"Unauthorized"}'
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return

        await self.app(scope, receive, send)