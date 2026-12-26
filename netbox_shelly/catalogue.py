"""Importa artefactos imutáveis directamente de uma árvore Git."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from django.db import transaction

from .models import Channel, Script, ScriptVersion


SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\Z")
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")
MAX_BLOB = 256 * 1024


class CatalogueError(Exception):
    pass


def git(repo, *args, missing=False):
    try:
        process = subprocess.run(
            ["git", "-C", str(repo), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CatalogueError("O comando Git não está disponível ou excedeu o tempo limite.") from exc
    if missing and process.returncode == 1:
        return None
    if process.returncode:
        raise CatalogueError("O Git devolveu um erro ao ler ou sincronizar o repositório.")
    return process.stdout


def blob(repo, commit, path):
    ref = f"{commit}:{path}"
    if git(repo, "cat-file", "-t", ref).strip() != b"blob":
        raise CatalogueError("O manifesto deve referenciar ficheiros.")
    if int(git(repo, "cat-file", "-s", ref)) > MAX_BLOB:
        raise CatalogueError("O ficheiro excede o tamanho permitido.")
    return git(repo, "cat-file", "blob", ref).decode("utf-8")


def read_manifest(repo, channel, commit):
    try:
        entries = json.loads(blob(repo, commit, "shelly.json"))["scripts"]
        if not isinstance(entries, list):
            raise TypeError
        seen = set()
        versions = []
        for entry in entries:
            name, path = entry["name"], entry["path"]
            if not SLUG.fullmatch(name) or name in seen:
                raise ValueError
            seen.add(name)
            file_path = PurePosixPath(path)
            if file_path.is_absolute() or ".." in file_path.parts or file_path.suffix != ".js":
                raise ValueError
            code = blob(repo, commit, path)
            if not code.strip() or "\x00" in code:
                raise ValueError
            digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
            if channel == Channel.PRD:
                version = entry["version"]
                if len(version) > 40 or not VERSION.fullmatch(version):
                    raise ValueError
            else:
                version = f"{channel}-{digest}"
            versions.append((name, version, commit, digest, code))
        return versions
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogueError(f"Manifesto ou script inválido em {channel}.") from exc


@transaction.atomic
def update_channel(channel, versions, *, current=True):
    current_ids = []
    for name, version, commit, digest, code in versions:
        script, _ = Script.objects.get_or_create(slug=name)
        artifact, _ = ScriptVersion.objects.get_or_create(
            script=script, channel=channel, version=version,
            defaults={"commit": commit, "digest": digest, "source": code},
        )
        if artifact.digest != digest or artifact.source != code:
            raise CatalogueError(f"A versão publicada de {name} mudou de conteúdo em {channel}.")
        current_ids.append(artifact.pk)
    if current:
        ScriptVersion.objects.filter(channel=channel, current=True).exclude(pk__in=current_ids).update(current=False)
        ScriptVersion.objects.filter(pk__in=current_ids, current=False).update(current=True)


@transaction.atomic
def import_channel(repo, channel):
    ref = f"refs/remotes/scripts/{channel}"
    if git(repo, "show-ref", "--verify", "--quiet", ref, missing=True) is None:
        update_channel(channel, [])
        return
    head = git(repo, "rev-parse", ref).decode("ascii").strip()
    if channel == Channel.PRD and not ScriptVersion.objects.filter(channel=channel).exists():
        # Na primeira importação, recuperar as versões PRD marcadas no manifesto.
        commits = git(repo, "log", "--first-parent", "--diff-filter=AM", "--reverse",
                      "--format=%H", ref, "--", "shelly.json").decode("ascii").splitlines()
        for commit in commits:
            if commit != head:
                update_channel(channel, read_manifest(repo, channel, commit), current=False)
    update_channel(channel, read_manifest(repo, channel, head))


def sync(url, cache):
    repo = Path(cache)
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / "HEAD").exists():
        git(repo, "init", "--bare", "--quiet")
    # O Git pode recusar a origem local montada no contentor com outro UID.
    # A excepção é limitada ao caminho configurado pelo operador.
    local = Path(url)
    trust = ("-c", f"safe.directory={local.resolve()}") if local.is_absolute() else ()
    git(repo, *trust, "fetch", "--quiet", "--prune", "--no-tags", "--", url,
        "+refs/heads/*:refs/remotes/scripts/*")
    errors = []
    for channel in Channel.values:
        try:
            import_channel(repo, channel)
        except CatalogueError as exc:
            errors.append(str(exc))
    return errors


def target_for(assignment):
    if assignment.policy == "pin":
        return assignment.pinned_version
    return ScriptVersion.objects.filter(
        script_id=assignment.script_id, channel=assignment.channel, current=True,
    ).first()
