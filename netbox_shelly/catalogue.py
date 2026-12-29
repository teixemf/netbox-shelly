"""Importa artefactos imutáveis directamente de uma árvore Git."""
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from django.db import transaction

from .models import Mapping, Policy, Promotion, Script, ScriptVersion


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


def matches(path, patterns):
    # Um asterisco cobre um componente. Dois cobrem zero ou mais directórios.
    for pattern in patterns.splitlines():
        if not pattern.strip():
            continue
        parts = pattern.strip().split("/")
        positions = {0}
        for component in path.split("/"):
            next_positions = set()
            for index in positions:
                while index < len(parts) and parts[index] == "**":
                    next_positions.add(index)
                    index += 1
                if index < len(parts) and fnmatchcase(component, parts[index]):
                    next_positions.add(index + 1)
            positions = next_positions
        if any(all(part == "**" for part in parts[index:]) for index in positions):
            return True
    return False


def discover(repo, repository, commit):
    entries = []
    for line in git(repo, "ls-tree", "-rz", commit).split(b"\0"):
        if not line or not line.startswith((b"100644 ", b"100755 ")):
            continue
        path = line.split(b"\t", 1)[1].decode("utf-8")
        if not path.endswith(".js") or not matches(path, repository.include) or matches(path, repository.exclude):
            continue
        if len(path) > 500:
            raise CatalogueError("O caminho de um script excede 500 caracteres.")
        name = hashlib.sha256(path.encode()).hexdigest()[:32]
        entries.append({"name": name, "path": path})
    return entries


def read_scripts(repo, mapping, commit):
    repository = mapping.repository
    try:
        if repository.manifest:
            entries = json.loads(blob(repo, commit, "shelly.json"))["scripts"]
        else:
            if mapping.releases:
                raise ValueError
            entries = discover(repo, repository, commit)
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
            if mapping.releases:
                version = entry["version"]
                if len(version) > 40 or not VERSION.fullmatch(version):
                    raise ValueError
            else:
                version = f"{mapping.channel_id}-{digest}" if repository.legacy else digest
            versions.append((name, path, version, commit, digest, code))
        return versions
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogueError(f"Manifesto ou script inválido em {mapping.channel}.") from exc


def update_channel(mapping, versions, *, current=True):
    current_ids = []
    for name, path, version, commit, digest, code in versions:
        script, _ = Script.objects.get_or_create(
            repository=mapping.repository, slug=name,
            defaults={"path": "" if mapping.repository.manifest else path},
        )
        artifact, _ = ScriptVersion.objects.get_or_create(
            script=script, channel=mapping.channel, version=version,
            defaults={"commit": commit, "digest": digest, "source": code},
        )
        if artifact.digest != digest or artifact.source != code:
            raise CatalogueError(f"A versão publicada de {name} mudou de conteúdo em {mapping.channel}.")
        current_ids.append(artifact.pk)
    if current:
        scoped = ScriptVersion.objects.filter(channel=mapping.channel, script__repository=mapping.repository)
        scoped.filter(current=True).exclude(pk__in=current_ids).update(current=False)
        scoped.filter(pk__in=current_ids, current=False).update(current=True)


def resolve(repo, mapping, default):
    if mapping.kind == Mapping.Kind.COMMIT:
        if not re.fullmatch("[0-9a-f]{40}", mapping.ref) or not git(
            repo, "for-each-ref", "--count=1", "--contains", mapping.ref, "refs/heads", "refs/tags"
        ):
            raise CatalogueError("Commit indisponível na origem.")
        return mapping.ref
    if mapping.kind == Mapping.Kind.DEFAULT:
        ref = default
    elif mapping.kind == Mapping.Kind.TAG:
        ref = "refs/tags/" + mapping.ref
    else:
        ref = "refs/heads/" + mapping.ref
    if not ref:
        raise CatalogueError("Branch principal indisponível.")
    git(repo, "check-ref-format", ref)
    return git(repo, "rev-parse", "--verify", ref + "^{commit}").decode("ascii").strip()


@transaction.atomic
def import_channel(repo, mapping, default):
    head = resolve(repo, mapping, default)
    versions = ScriptVersion.objects.filter(channel=mapping.channel, script__repository=mapping.repository)
    if mapping.releases and not versions.exists():
        commits = git(repo, "log", "--first-parent", "--diff-filter=AM", "--reverse",
                      "--format=%H", head, "--", "shelly.json").decode("ascii").splitlines()
        for commit in commits:
            if commit != head:
                update_channel(mapping, read_scripts(repo, mapping, commit), current=False)
    update_channel(mapping, read_scripts(repo, mapping, head))


def sync(repository, cache):
    repo = Path(cache) / str(repository.pk)
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / "HEAD").exists():
        git(repo, "init", "--bare", "--quiet")
    url = repository.url
    if not url:
        raise CatalogueError("Origem por configurar.")
    local = Path(url)
    trust = ("-c", f"safe.directory={local.resolve()}") if local.is_absolute() else ()
    git(repo, *trust, "fetch", "--atomic", "--quiet", "--prune", "--no-tags", "--", url,
        "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
    mappings = list(repository.mapping_set.filter(enabled=True, channel__enabled=True).select_related("channel"))
    default = ""
    if any(mapping.kind == Mapping.Kind.DEFAULT for mapping in mappings):
        response = git(repo, *trust, "ls-remote", "--symref", "--", url, "HEAD")
        for line in response.decode().splitlines():
            if line.startswith("ref: refs/heads/"):
                default = line.split()[1]
    valid = set()
    for mapping in mappings:
        try:
            import_channel(repo, mapping, default)
        except (CatalogueError, OSError, UnicodeError) as exc:
            mapping.error = str(exc)[:240]
        else:
            mapping.error = ""
            valid.add((repository.pk, mapping.channel_id))
        mapping.save(update_fields=["error"])
    return valid


def channel_version(script_id, channel_id, *, promotion_only=False):
    promotion = Promotion.objects.filter(
        script_id=script_id, channel_id=channel_id, review=Promotion.Review.APPROVED,
    ).select_related("artifact").first()
    if promotion:
        return promotion.artifact
    if promotion_only:
        return None
    return ScriptVersion.objects.filter(script_id=script_id, channel_id=channel_id, current=True).first()


def target_for(assignment, *, promotion_only=False):
    if assignment.policy == Policy.PIN:
        artifact = assignment.pinned_version
        if not promotion_only and artifact and artifact.channel_id == assignment.channel_id:
            return artifact
        return None
    return channel_version(assignment.script_id, assignment.channel_id, promotion_only=promotion_only)
