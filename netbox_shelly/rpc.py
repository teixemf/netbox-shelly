"""Transporte e upload adaptados de shelly_scripts/scripts/shelly_cli.py."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


DEFAULT_TIMEOUT = 5
PUT_CODE_CHUNK_SIZE = 900


class ShellyCliError(RuntimeError):
    """Erro previsivel do fluxo de CLI."""


class RequestError(ShellyCliError):
    """Não foi recebida uma resposta HTTP fiável."""


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ShellyRpcClient:
    def __init__(self, host, user=None, password=None, timeout=DEFAULT_TIMEOUT):
        self.rpc_url = f"http://{host}/rpc"
        self.timeout = timeout
        handlers = [RefuseRedirects(), urllib.request.ProxyHandler({})]
        if user is not None:
            passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            passwords.add_password(None, self.rpc_url, user, password or "")
            handlers.append(urllib.request.HTTPDigestAuthHandler(passwords))
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, method, request):
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                data = json.loads(response.read(512 * 1024))
        except urllib.error.HTTPError as exc:
            raise ShellyCliError(f"RPC {method}: HTTP {exc.code}.") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RequestError(f"RPC {method}: sem resposta.") from None
        except (ValueError, UnicodeError):
            raise ShellyCliError(f"RPC {method}: resposta inválida.") from None
        if not isinstance(data, dict) or "error" in data:
            raise ShellyCliError(f"RPC {method}: falhou.")
        return data.get("result", data.get("params", data))

    def rpc(self, method, params=None):
        payload = {
            "id": int(time.time() * 1000) % 1000000,
            "src": "netbox-shelly",
            "method": method,
            "params": params or {},
        }
        request = urllib.request.Request(
            self.rpc_url, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        return self.request(method, request)

    def get(self, method, params):
        query = urllib.parse.urlencode(encode_rpc_query_params(params), quote_via=urllib.parse.quote)
        return self.request(method, urllib.request.Request(f"{self.rpc_url}/{method}?{query}"))


def encode_rpc_query_params(params: dict[str, Any]) -> dict[str, str]:
    return {key: encode_rpc_query_value(value) for key, value in params.items()}


def encode_rpc_query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def upload_script_code(client: ShellyRpcClient, script_id: int, code: str) -> None:
    for index, chunk in enumerate(split_code_chunks(code, PUT_CODE_CHUNK_SIZE)):
        write_script_chunk(client, script_id, chunk, append=index != 0)

    verify_uploaded_code(client, script_id, code)


def write_script_chunk(
    client: ShellyRpcClient,
    script_id: int,
    chunk: str,
    append: bool,
) -> None:
    params = {
        "id": script_id,
        "code": chunk,
        "append": append,
    }
    result = client.get("Script.PutCode", params)
    if "len" not in result:
        raise ShellyCliError("Script.PutCode devolveu uma resposta inesperada.")


def split_code_chunks(code: str, max_bytes: int) -> list[str]:
    chunks: list[str] = []
    current_chars: list[str] = []
    current_size = 0

    for char in code:
        encoded = char.encode("utf-8")
        encoded_size = len(encoded)

        if encoded_size > max_bytes:
            raise ShellyCliError(
                "Encontrado um caractere maior do que o limite de chunk UTF-8."
            )

        if current_chars and current_size + encoded_size > max_bytes:
            chunks.append("".join(current_chars))
            current_chars = [char]
            current_size = encoded_size
            continue

        current_chars.append(char)
        current_size += encoded_size

    if current_chars:
        chunks.append("".join(current_chars))

    if not chunks:
        raise ShellyCliError("O script ficou vazio apos o render do deploy.")

    return chunks

def read_code(client, script_id):
    chunks = []
    offset = 0
    while offset <= 256 * 1024:
        reply = client.rpc("Script.GetCode", {"id": script_id, "offset": offset})
        data, left = reply.get("data"), reply.get("left")
        if not isinstance(data, str) or not isinstance(left, int) or left < 0:
            break
        chunks.append(data)
        offset += len(data.encode("utf-8"))
        if left == 0:
            return "".join(chunks)
        if not data:
            break
    raise ShellyCliError("Não foi possível ler o código completo.")


def verify_uploaded_code(client, script_id, expected_code):
    if read_code(client, script_id) != expected_code:
        raise ShellyCliError("O código lido difere do código enviado.")
