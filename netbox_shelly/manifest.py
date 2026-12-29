"""Parse untrusted manifest data and build reproducible distribution snapshots."""
import hashlib
import json
from importlib.resources import files
from pathlib import PurePosixPath

from django.utils.translation import gettext as _
from jsonschema import Draft202012Validator

MANIFEST = "shelly-applications-manifest.json"
MAX_FILE = 256 * 1024
MAX_SNAPSHOT = 8 * MAX_FILE
SCHEMA = Draft202012Validator(json.loads(files("netbox_shelly").joinpath(
    "schemas", "shelly-applications-manifest-v1.json",
).read_text(encoding="utf-8")))


class ManifestError(ValueError):
    pass


def json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError(_("The manifest contains a duplicate JSON key."))
        result[key] = value
    return result


def invalid_constant(value):
    raise ManifestError(_("The manifest contains an invalid JSON number."))


def safe_path(value, javascript=False):
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() != value or value == "." or ".." in path.parts
            or chr(92) in value or ":" in value or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or (javascript and path.suffix != ".js")):
        raise ManifestError(_("The manifest contains an unsafe file path."))
    return value


def component_order(components):
    by_id = {component["id"]: component for component in components}
    if len(by_id) != len(components):
        raise ManifestError(_("Component identifiers must be unique within an application."))
    ordered, active, visited = [], set(), set()

    def visit(identifier):
        if identifier in active:
            raise ManifestError(_("Component dependencies contain a cycle."))
        if identifier not in by_id:
            raise ManifestError(_("A component refers to an unknown dependency."))
        if identifier in visited:
            return
        active.add(identifier)
        for dependency in by_id[identifier].get("depends_on", []):
            visit(dependency)
        active.remove(identifier)
        visited.add(identifier)
        ordered.append(identifier)

    for identifier in by_id:
        visit(identifier)
    return ordered


def parse_manifest(raw):
    try:
        manifest = json.loads(raw, object_pairs_hook=json_object, parse_constant=invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, ManifestError):
            raise
        raise ManifestError(_("The manifest must contain valid UTF-8 JSON.")) from None
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ManifestError(_("The application manifest schema version is unsupported."))
    error = next(SCHEMA.iter_errors(manifest), None)
    if error:
        # Report schema location, without echoing any contents of the untrusted file.
        location = ".".join(map(str, error.absolute_path)) or "$"
        raise ManifestError(_("Invalid manifest field at %(path)s (%(rule)s).") % {
            "path": location, "rule": error.validator,
        })
    applications = manifest["applications"]
    if len({app["id"] for app in applications}) != len(applications):
        raise ManifestError(_("Application identifiers must be unique."))
    for app in applications:
        component_order(app["components"])
        for component in app["components"]:
            safe_path(component["fname"], javascript=True)
        if app.get("doc"):
            safe_path(app["doc"])
        for parameter in app.get("parameters", {}).values():
            if parameter.get("secret") and (parameter["type"] != "string" or "default" in parameter):
                raise ManifestError(_("A secret must be a string and cannot have a default value."))
            if "default" in parameter and not valid_value(parameter["default"], parameter["type"]):
                raise ManifestError(_("A parameter default has the wrong type."))
    return applications


def valid_value(value, type_name):
    return type(value) in {
        "string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,),
    }[type_name]


def snapshot(app, contents):
    entries = []
    order = component_order(app["components"])
    components = {component["id"]: component for component in app["components"]}
    for identifier in order:
        component = components[identifier]
        source = contents.get(component["fname"])
        if source is None:
            raise ManifestError(_("A component file is missing or exceeds the size limit."))
        if not source.strip() or "\x00" in source:
            raise ManifestError(_("A component script is empty or contains invalid characters."))
        entries.append({
            "id": identifier, "fname": component["fname"], "code": source,
            "depends_on": sorted(component.get("depends_on", [])),
            "start_on_boot": component.get("start_on_boot", False),
        })
    if app.get("doc") and app["doc"] not in contents:
        raise ManifestError(_("The documentation file is missing or exceeds the size limit."))
    return {
        "version": app["version"], "components": entries, "compatibility": app.get("compatibility", {}),
        "parameters": {key: {k: v for k, v in spec.items() if k != "description"}
                       for key, spec in app.get("parameters", {}).items()},
    }


def content_digest(definition):
    try:
        data = json.dumps(definition, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError):
        raise ManifestError(_("The distribution definition is invalid.")) from None
    if any(len(component["code"].encode("utf-8")) > MAX_FILE for component in definition["components"]):
        raise ManifestError(_("A component file is missing or exceeds the size limit."))
    if len(data) > MAX_SNAPSHOT:
        raise ManifestError(_("The application snapshot exceeds the size limit."))
    return hashlib.sha256(data).hexdigest()
