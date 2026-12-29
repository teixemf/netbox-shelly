"""Resolve parâmetros e credenciais no worker, antes de enviar o script."""
import json
from pathlib import Path
import re
from stat import S_ISREG

from django.utils.crypto import salted_hmac

MAX_PARAMETERS = 16 * 1024
MAX_SECRET = 4096
MAX_CREDENTIALS = 32
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


class ParameterError(ValueError):
    pass


def encode(values):
    try:
        serialized = json.dumps(values, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        raise ParameterError("Os parâmetros devem conter valores JSON válidos.") from None
    if len(serialized) > MAX_PARAMETERS:
        raise ParameterError("Os parâmetros excedem o tamanho permitido.")
    return serialized


def validate_parameters(values, references):
    if not isinstance(values, dict) or not isinstance(references, dict):
        raise ParameterError("Os parâmetros e as referências devem ser objectos JSON.")
    if not all(isinstance(key, str) and key for key in (*values, *references)):
        raise ParameterError("Os nomes dos parâmetros devem ser texto.")
    if values.keys() & references.keys():
        raise ParameterError("Um parâmetro só pode ter um valor ou uma referência.")
    if len(references) > MAX_CREDENTIALS or any(
        not isinstance(alias, str) or not ALIAS.fullmatch(alias) for alias in references.values()
    ):
        raise ParameterError("Usa até 32 referências com nomes simples de ficheiro.")
    encode(values)
    encode(references)


def read_secret(directory, alias):
    if not directory or not isinstance(alias, str) or not ALIAS.fullmatch(alias):
        raise ParameterError("Uma referência de credencial está indisponível.")
    try:
        root = Path(directory).resolve(strict=True)
        path = (root / alias).resolve(strict=True)
        if not path.is_relative_to(root) or not S_ISREG(path.stat().st_mode):
            raise OSError
        with path.open("rb") as stream:
            value = stream.read(MAX_SECRET + 1)
        if not value or len(value) > MAX_SECRET:
            raise OSError
        return value.decode("utf-8").removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeError, ValueError, RuntimeError):
        raise ParameterError("Uma referência de credencial está indisponível.") from None


def render_source(source, values, references, directory):
    validate_parameters(values, references)
    if not values and not references:
        return source, ""
    resolved = {key: read_secret(directory, alias) for key, alias in references.items()}
    encoded = json.dumps(encode({**values, **resolved}))
    rendered = f"let SHELLY_PARAMS = JSON.parse({encoded});\n{source}"
    return rendered, payload_fingerprint(rendered)


def payload_fingerprint(source):
    return salted_hmac("netbox_shelly.payload", source, algorithm="sha256").hexdigest()
