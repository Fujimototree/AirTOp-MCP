"""Reviewable, source-bound file transactions shared by model and traffic tools."""
from pathlib import Path
import hashlib
import json
import os
import re
import uuid
from core import read_text, utc_now, write_json
from project_lock import project_lock


def sha256(payload):
    return hashlib.sha256(payload).hexdigest()


def source_snapshot(directory):
    """Bind unchanged referenced tables too, not just eventual destinations."""
    paths = [directory / "model.prj", *sorted((directory / "data").rglob("*.csv"))]
    values = {}
    for path in paths:
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError("A project input link leaves the owned project")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        values[path.relative_to(directory).as_posix()] = digest.hexdigest()
    return values


def adapter_snapshot(bridge, version):
    root, _ = bridge.installation(version)
    paths = [root / "resources/airtop/metadata/versioninfo.prop", root / "airtop.jar"]
    for base in [root / "resources/airtop/profile/default-project",
                 root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference"]:
        if base.is_dir():
            paths.extend(sorted(base.rglob("*.csv")))
    values = {}
    for path in paths:
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
            values[path.relative_to(root).as_posix()] = digest.hexdigest()
    return values


def mark_modified(directory):
    """Caller owns the edit lock. Keep prior run artifacts as historical evidence."""
    manifest = json.loads(read_text(directory / "project.json"))
    manifest["model_revision"] = uuid.uuid4().hex
    manifest["modified_at"] = utc_now()
    write_json(directory / "project.json", manifest)
    return manifest["model_revision"]


def destination(directory, relative):
    relative = Path(relative)
    target = (directory / relative).resolve()
    if relative.is_absolute() or ".." in relative.parts or not target.is_relative_to(directory.resolve()):
        raise ValueError("Plan destination must stay within its project")
    allowed = target == (directory / "model.prj").resolve() or (
        target.is_relative_to((directory / "data").resolve()) and (
            target.suffix == ".csv" or target.name == "AirportControllerTaskTypeFeatured.wsch"))
    if not allowed:
        raise ValueError("Only project data CSVs and model.prj can be staged")
    return target


def plan_folder(directory, namespace, plan_id=None):
    if not re.fullmatch(r"[a-z][a-z_]{0,31}", namespace):
        raise ValueError("Invalid plan namespace")
    folder = directory / (namespace + "_plans")
    if plan_id is not None:
        if not re.fullmatch(r"[a-f0-9]{32}", plan_id):
            raise ValueError("Invalid plan ID")
        folder /= plan_id
    if not folder.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Plan directory leaves project")
    return folder


def stage_plan(bridge, project_id, namespace, changes, metadata, allow_noop=False):
    directory, manifest = bridge.manifest(project_id)
    with project_lock(directory):
        bridge.require_idle(directory)
        if manifest["version"] not in ("B5", "B54"):
            raise ValueError("No write adapter for this version")
        if not changes and not allow_noop:
            raise ValueError("Supply at least one file change")
        pending = []
        seen = set()
        for relative, payload in changes.items():
            if payload is not None and not isinstance(payload, bytes):
                raise ValueError("Staged content must be bytes or a supported empty-placeholder removal")
            target = destination(directory, relative)
            if target in seen:
                raise ValueError("Duplicate normalized destination")
            seen.add(target)
            before = target.read_bytes() if target.exists() else None
            if payload is None and before is not None:
                if namespace != "model" or target.name not in {"AirportControllerTaskTypeFeatured.csv", "AirportControllerTaskTypeFeatured.wsch"}:
                    raise ValueError("Removal is limited to obsolete airport controller task placeholders")
                from core import Table
                if Table(target).rows:
                    raise ValueError("Cannot remove a populated airport controller task table")
            if before == payload:
                continue
            pending.append((target.relative_to(directory).as_posix(), before, payload))
        if not pending and not allow_noop:
            return {"state": "unchanged", "project_id": project_id, "project_modified": False}
        plan_id = uuid.uuid4().hex
        folder = plan_folder(directory, namespace, plan_id)
        folder.mkdir(parents=True)
        write_json(folder / "inputs.json", source_snapshot(directory))
        write_json(folder / "adapter.json", adapter_snapshot(bridge, manifest["version"]))
        files = []
        for relative, before, payload in pending:
            staged = folder / "staged" / relative
            if payload is not None:
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_bytes(payload)
            files.append({"relative": relative, "before_sha256": sha256(before) if before is not None else None,
                          "after_sha256": sha256(payload) if payload is not None else None,
                          "bytes": len(payload) if payload is not None else 0})
        plan = {"plan_id": plan_id, "project_id": project_id, "version": manifest["version"],
                "namespace": namespace, "created_at": utc_now(), "files": files,
                "inputs_sha256": sha256((folder / "inputs.json").read_bytes()),
                "adapter_sha256": sha256((folder / "adapter.json").read_bytes()),
                "manifest_sha256": sha256((directory / "project.json").read_bytes()),
                "metadata": metadata, "application_validated": False}
        write_json(folder / "plan.json", plan)
        (folder / "plan.sha256").write_text(sha256((folder / "plan.json").read_bytes()), encoding="ascii")
        return {"state": "planned", "plan": plan, "project_modified": False}


def apply_plan(bridge, project_id, namespace, plan_id):
    directory, manifest = bridge.manifest(project_id)
    with project_lock(directory):
        bridge.require_idle(directory)
        folder = plan_folder(directory, namespace, plan_id)
        plan_path = folder / "plan.json"
        if sha256(plan_path.read_bytes()) != (folder / "plan.sha256").read_text(encoding="ascii"):
            raise ValueError("Plan metadata changed; rebuild the plan")
        plan = json.loads(read_text(plan_path))
        if plan["project_id"] != project_id or plan["version"] != manifest["version"] or plan["namespace"] != namespace:
            raise ValueError("Plan target mismatch")
        if (folder / "applied.json").exists():
            raise ValueError("Plan already applied")
        original_manifest = (directory / "project.json").read_bytes()
        if sha256(original_manifest) != plan["manifest_sha256"]:
            raise ValueError("Project revision changed; rebuild the plan")
        if sha256((folder / "inputs.json").read_bytes()) != plan["inputs_sha256"]:
            raise ValueError("Plan source evidence changed; rebuild the plan")
        if source_snapshot(directory) != json.loads(read_text(folder / "inputs.json")):
            raise ValueError("A referenced project input changed; rebuild the plan")
        if sha256((folder / "adapter.json").read_bytes()) != plan["adapter_sha256"]:
            raise ValueError("Adapter evidence changed; rebuild the plan")
        if adapter_snapshot(bridge, manifest["version"]) != json.loads(read_text(folder / "adapter.json")):
            raise ValueError("Installation/schema/defaults changed; rebuild the plan")
        pending = []
        for item in plan["files"]:
            target = destination(directory, item["relative"])
            staged = (folder / "staged" / item["relative"]).resolve()
            if not staged.is_relative_to((folder / "staged").resolve()):
                raise ValueError("Invalid staged path")
            before = target.read_bytes() if target.exists() else None
            if (sha256(before) if before is not None else None) != item["before_sha256"]:
                raise ValueError("Project input changed; rebuild the plan")
            payload = staged.read_bytes() if item["after_sha256"] is not None else None
            if payload is not None and sha256(payload) != item["after_sha256"]:
                raise ValueError("Staged file changed; rebuild the plan")
            pending.append((target, before, payload))
        committed = []
        temporary_files = []
        try:
            for target, before, payload in pending:
                backup = folder / "before" / target.relative_to(directory)
                if before is not None:
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    backup.write_bytes(before)
                if payload is None:
                    target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    temporary = target.with_name(target.name + "." + plan_id + ".tmp")
                    temporary_files.append(temporary)
                    temporary.write_bytes(payload)
                    os.replace(temporary, target)
                committed.append((target, before))
            revision = mark_modified(directory)
            receipt = {"state": "applied", "project_id": project_id, "plan_id": plan_id,
                       "version": manifest["version"], "namespace": namespace, "model_revision": revision,
                       "files": plan["files"], "metadata": plan["metadata"], "applied_at": utc_now(),
                       "application_validated": False}
            write_json(folder / "applied.json", receipt)
        except BaseException:
            for target, before in reversed(committed):
                if before is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_bytes(before)
            (directory / "project.json").write_bytes(original_manifest)
            raise
        finally:
            for temporary in temporary_files:
                temporary.unlink(missing_ok=True)
        return receipt
