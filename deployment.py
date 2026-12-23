"""Portable machine configuration and conservative AirTOp runtime diagnostics.

No global MCP configuration, software installation, or authorization is changed.
Paths are interpreted once here; adapters consume the resolved configuration.
"""
from __future__ import annotations

from pathlib import Path
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
import zipfile


VERSIONS = {"B5": "2.3.29B5", "B54": "2.3.29B54"}
ENTRYPOINT = "com.airtopsoft.airtop.gui.TAtoMainPanel"
REQUIRED_COLUMNS = {
    "B5": {"Airport": {"ICAOID", "Name"}, "Waypoint": {"ID", "2DLocation"}},
    "B54": {"Airport": {"ID", "Name"}, "Waypoint": {"ID", "2DLocation"}},
}
PATH_FIELDS = {"source_root", "runtime_root", "java_executable", "jobs_root", "state_root", "temp_root", "cache_root", "poppler_bin"}


def sha256_file(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def atomic_json(path, value, backup=False):
    """Idempotent machine configuration writes with retained before bytes."""
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return atomic_config(path, data, backup)


def atomic_config(path, data, backup=False):
    path = Path(path)
    if path.exists() and path.read_bytes() == data:
        return {"path": str(path), "changed": False, "backup": None}
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = None
    if backup and path.exists():
        digest = sha256_file(path)[:16]
        saved = path.with_name(path.name + ".before-" + digest)
        if not saved.exists():
            shutil.copy2(path, saved)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return {"path": str(path), "changed": True, "backup": str(saved) if saved else None}


def package_root():
    return Path(__file__).resolve().parent


def default_project_root():
    package = package_root()
    return package.parent.parent if package.parent.name == "src" else package


def _expand(value, variables, environment):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Configuration paths must be nonempty strings")
    def substitute(match):
        name = match[1]
        if name in variables:
            return str(variables[name])
        if name.startswith("ENV:") and environment.get(name[4:]):
            return environment[name[4:]]
        raise ValueError("Unresolved configuration variable: " + name)
    return re.sub(r"\$\{([^}]+)\}", substitute, value)


def load_config(config_path, environment=None):
    """Relative paths use the config directory; named roots are explicit.

    AIRTOP_JOBS_ROOT and AIRTOP_<adapter>_{SOURCE_ROOT,RUNTIME_ROOT,
    JAVA_EXECUTABLE} override paths only, never runtime authorization switches.
    """
    environment = os.environ if environment is None else environment
    path = Path(config_path).expanduser().resolve()
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict) or not isinstance(config.get("installations"), dict):
        raise ValueError("Configuration must contain an installations object")
    config = copy.deepcopy(config)
    variables = {"CONFIG_DIR": path.parent, "PLUGIN_ROOT": package_root()}
    root_value = _expand(config.get("project_root", "."), variables, environment)
    project = Path(root_value)
    if not project.is_absolute():
        project = path.parent / project
    variables["PROJECT_ROOT"] = project.resolve()
    def resolved(value):
        item = Path(_expand(value, variables, environment)).expanduser()
        return str((item if item.is_absolute() else path.parent / item).resolve())
    config["project_root"] = str(variables["PROJECT_ROOT"])
    config.setdefault("state_root", "${PROJECT_ROOT}/.local")
    config.setdefault("temp_root", "${PROJECT_ROOT}/.local/tmp")
    config.setdefault("cache_root", "${PROJECT_ROOT}/.local/cache")
    config["jobs_root"] = environment.get("AIRTOP_JOBS_ROOT", config.get("jobs_root", "${PROJECT_ROOT}/experiments/jobs"))
    for key in PATH_FIELDS:
        if key in config and config[key] is not None:
            config[key] = resolved(config[key])
    if not isinstance(config.get("procedure_source_roots", []), list):
        raise ValueError("procedure_source_roots must be an array of paths")
    config["procedure_source_roots"] = [resolved(value) for value in config.get("procedure_source_roots", [])]
    for version, settings in config["installations"].items():
        if not isinstance(settings, dict):
            raise ValueError("Installation settings must be objects")
        prefix = "AIRTOP_" + version.upper() + "_"
        for key in ("source_root", "runtime_root", "java_executable"):
            value = environment.get(prefix + key.upper(), settings.get(key))
            if value is not None:
                settings[key] = resolved(value)
        if "java_executable" not in settings and config.get("java_executable"):
            settings["java_executable"] = config["java_executable"]
        if not isinstance(settings.get("runtime_enabled", False), bool):
            raise ValueError("runtime_enabled must be a JSON boolean")
    timeout = config.get("run_timeout_seconds", 240)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError("run_timeout_seconds must be a positive integer")
    return config


def read_release(root):
    path = Path(root) / "resources/airtop/metadata/versioninfo.prop"
    if not path.is_file():
        return None
    matches = re.findall(r"^version=([^\r\n]+)\s*$", path.read_text(encoding="utf-8-sig"), re.M)
    return matches[0].strip() if len(matches) == 1 else None


def inspect_headers(root, version):
    """Read default schemas without creating tables or inferring full support."""
    schemas = []
    default = Path(root) / "resources/airtop/profile/default-project"
    for kind, required in REQUIRED_COLUMNS.get(version, {}).items():
        paths = list(default.rglob(kind + ".csv")) if default.is_dir() else []
        item = {"object_type": kind, "matches": len(paths), "required_columns": sorted(required), "matches_required_columns": False}
        if len(paths) == 1:
            raw = paths[0].read_bytes()
            lines = raw.decode("utf-8-sig").splitlines()
            comments = [line for line in lines if line.startswith("#")]
            columns = comments[1][1:].split() if len(comments) > 1 else []
            item.update(path=str(paths[0]), header=comments[0] if comments else None,
                        columns=columns, sha256=hashlib.sha256(raw).hexdigest(),
                        matches_required_columns=bool(comments and comments[0].startswith("#Header:")) and required.issubset(columns))
        schemas.append(item)
    return schemas


def inspect_java(executable, temp_root=None):
    if not executable or not Path(executable).is_file():
        return {"path": executable, "available": False, "major": None, "error": "Configure an existing Java executable"}
    env = os.environ.copy()
    if temp_root:
        env.update({key: str(temp_root) for key in ("TEMP", "TMP", "TMPDIR")})
    try:
        result = subprocess.run([str(executable), "-version"], capture_output=True, text=True, errors="replace", timeout=10,
                                env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        text = (result.stderr + result.stdout).strip()
        match = re.search(r'version\s+"(\d+)(?:\.(\d+))?', text)
        major = (int(match[2]) if match[1] == "1" and match[2] else int(match[1])) if match else None
        return {"path": str(executable), "available": result.returncode == 0, "major": major,
                "is_64bit": "64-Bit" in text or "64-bit" in text, "version_output": text[:1000]}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"path": str(executable), "available": False, "major": None, "error": str(error)}


def diagnose_installation(config, version, check_java=True):
    setting = config["installations"][version]
    root = Path(setting.get("source_root", ""))
    release = read_release(root) if setting.get("source_root") else None
    known = version in VERSIONS and release == VERSIONS[version]
    result = {"version": version, "release": release, "expected_release": VERSIONS.get(version),
              "source_root": str(root) if setting.get("source_root") else None,
              "recognized_adapter": known, "runtime_enabled": setting.get("runtime_enabled", False),
              "runtime_validation": setting.get("runtime_validation", "not_run"),
              "adapter_storage": "project_properties" if version == "B5" else "AdapterSetting.csv" if version == "B54" else None,
              "authorization": "not_checked; use the software's normal authorization environment",
              "runtime_ready": False, "errors": []}
    if not known:
        result["mode"] = "read_only_diagnostics"
        result["errors"].append("No validated adapter for this configured key and exact release")
        result["tables"] = []
        return result
    result["tables"] = inspect_headers(root, version)
    result["basic_schema_fields_detected"] = all(item["matches_required_columns"] for item in result["tables"])
    result["mode"] = "B5_validated_subset" if version == "B5" else "B54_offline_subset"
    if not result["basic_schema_fields_detected"]:
        result["errors"].append("The installed default tables do not match required basic fields")
    runtime_value = setting.get("runtime_root")
    runtime = Path(runtime_value) if runtime_value else None
    result["runtime_root"] = str(runtime) if runtime else None
    result["runtime_release"] = read_release(runtime) if runtime else None
    runtime_ok = runtime is not None and runtime.resolve() != root.resolve() and (runtime / "airtop.jar").is_file() and result["runtime_release"] == release
    result["isolated_runtime_matches"] = runtime_ok
    if check_java:
        result["java"] = inspect_java(setting.get("java_executable"), config.get("temp_root"))
    else:
        result["java"] = {"path": setting.get("java_executable"), "available": None, "major": None, "checked": False}
    if version == "B54":
        result["runtime_block_reason"] = "B54 runtime and new procedure writes have not been validated"
    elif not setting.get("runtime_enabled", False):
        result["runtime_block_reason"] = "runtime_enabled is false"
    elif not runtime_ok:
        result["runtime_block_reason"] = "Prepare an isolated runtime copy matching this exact release"
    elif check_java and not (result["java"].get("available") and result["java"].get("major") == 8 and result["java"].get("is_64bit")):
        result["runtime_block_reason"] = "The B5 adapter requires a working 64-bit Java 8 executable"
    elif not result["basic_schema_fields_detected"]:
        result["runtime_block_reason"] = "Required basic schema fields were not detected"
    elif not check_java:
        result["runtime_ready"] = None
        result["runtime_block_reason"] = "Java has not been probed; call doctor before execution"
    elif os.name != "nt":
        result["runtime_block_reason"] = "The current native runtime launcher is validated only on Windows"
    else:
        result["runtime_ready"] = True
    return result


def diagnose(config, check_java=True):
    installations = [diagnose_installation(config, version, check_java) for version in config["installations"]]
    return {"project_root": config["project_root"], "jobs_root": config["jobs_root"],
            "state_root": config["state_root"], "temp_root": config["temp_root"], "cache_root": config["cache_root"],
            "platform": sys.platform, "installations": installations,
            "scope": "local files, exact release, basic field detection and Java readiness; not module authorization or behavioral conformance"}


def runtime_environment(config, version):
    """Create task-owned runtime state and force task files off the system drive."""
    state = Path(config["state_root"]) / "runtime" / version
    home = state / "user-home"
    temp = Path(config["temp_root"]) / version
    cache = Path(config["cache_root"])
    preferences = state / "java-preferences"
    for path in (home, temp, cache, preferences):
        path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({key: str(temp) for key in ("TEMP", "TMP", "TMPDIR")})
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PIP_CACHE_DIR=str(cache / "pip"), XDG_CACHE_HOME=str(cache))
    return {"home": home, "temp": temp, "preferences": preferences, "env": env}


def input_manifest(directory):
    """Capture pre-run byte identity before AirTOp writes calculated profiles."""
    directory = Path(directory)
    files = [directory / "model.prj"]
    for path in (directory / "data").rglob("*.csv"):
        relative = path.relative_to(directory / "data")
        if not any(part.lower() in {"report", "meta", "events"} for part in relative.parts[:-1]):
            files.append(path)
    records = [{"path": path.relative_to(directory).as_posix(), "sha256": sha256_file(path)} for path in sorted(files) if path.is_file()]
    digest = hashlib.sha256(json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"algorithm": "sha256", "files": records, "sha256": digest}


def machine_config(root, sources, runtimes=None, java=None, enable_b5=False, poppler=None):
    root = Path(root).resolve()
    java = java or {}
    runtimes = runtimes or {}
    installs = {}
    def portable(value):
        path = Path(value).resolve()
        return "${PROJECT_ROOT}/" + path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
    for version, source in sources.items():
        if version not in VERSIONS:
            raise ValueError("Only B5 and B54 have adapters; use a read-only diagnostic config for another release")
        installs[version] = {"source_root": portable(source), "runtime_enabled": bool(enable_b5 and version == "B5"),
                             "runtime_validation": "not_run_on_this_machine"}
        if version in runtimes:
            installs[version]["runtime_root"] = portable(runtimes[version])
        if version in java:
            installs[version]["java_executable"] = portable(java[version])
    result = {"schema_version": "1.0", "project_root": "..", "jobs_root": "${PROJECT_ROOT}/experiments/jobs",
              "state_root": "${PROJECT_ROOT}/.local", "temp_root": "${PROJECT_ROOT}/.local/tmp", "cache_root": "${PROJECT_ROOT}/.local/cache",
              "run_timeout_seconds": 240, "installations": installs,
              "procedure_source_roots": ["${PROJECT_ROOT}/docs/charts/source", "${PROJECT_ROOT}/inputs"]}
    if poppler:
        result["poppler_bin"] = portable(poppler)
    return result


def mcp_connection(package, config_path, python, root):
    package, config_path, root = Path(package).resolve(), Path(config_path).resolve(), Path(root).resolve()
    temp = root / ".local/tmp"
    return {"mcpServers": {"airtop": {"type": "stdio", "command": str(Path(python).resolve()),
              "args": ["-u", str(package / "server.py"), "--config", str(config_path)], "cwd": str(package),
              "env": {"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}}}}


def configure_machine(root, sources, runtimes=None, java=None, enable_b5=False, poppler=None, python=None, package=None):
    root = Path(root).resolve()
    package = Path(package or package_root()).resolve()
    for item in (root / ".local/tmp", root / ".local/cache", root / "inputs", root / "docs/charts/source"):
        item.mkdir(parents=True, exist_ok=True)
    target = root / "config/config.local.json"
    config = machine_config(root, sources, runtimes, java, enable_b5, poppler)
    writes = [atomic_json(target, config, backup=True)]
    connection = mcp_connection(package, target, python or sys.executable, root)
    connection_path = root / "config/mcp.local.json"
    writes.append(atomic_json(connection_path, connection, backup=True))
    codex_path = root / "config/codex-mcp.local.toml"
    server = connection["mcpServers"]["airtop"]
    def quote(value):
        return json.dumps(value, ensure_ascii=False)
    lines = ["[mcp_servers.airtop]", f"command = {quote(server['command'])}",
             f"args = {quote(server['args'])}", f"cwd = {quote(server['cwd'])}",
             "startup_timeout_sec = 30", "tool_timeout_sec = 300", "", "[mcp_servers.airtop.env]"]
    lines.extend(f"{key} = {quote(value)}" for key, value in server["env"].items())
    writes.append(atomic_config(codex_path, ("\n".join(lines) + "\n").encode("utf-8"), backup=True))
    # Compatibility machine profile for old scripts. It is generated, never packaged.
    resolved = load_config(target)
    writes.append(atomic_json(package / "config.local.json", resolved, backup=True))
    writes.append(atomic_json(package / "mcp.tested.json", mcp_connection(package, target, python or sys.executable, root), backup=True))
    return {"config": str(target), "connection": str(connection_path), "codex_connection": str(codex_path), "writes": writes}


def create_source_archive(output, package=None, project=None):
    """Include authored source and workflows, never the simulator, activation files or jobs."""
    package = Path(package or package_root()).resolve()
    project = Path(project or default_project_root()).resolve()
    output = Path(output).resolve()
    if output.is_relative_to(package):
        raise ValueError("Write the source archive outside the directory being packaged")
    sources = []
    for path in package.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(package)
        if any(part in {".venv", "__pycache__", "node_modules", ".local", ".git"} for part in relative.parts):
            continue
        if path.name in {"config.local.json", "mcp.tested.json", "procedure_verification.json", "verification.json"} or ".before-" in path.name:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(package):
            continue
        if len(relative.parts) > 1 and relative.parts[0] not in {"skills", "tests", ".github", "examples"}:
            continue
        if path.name.startswith(("smoke_procedures.", ".env")) or ".local." in path.name:
            continue
        if relative.as_posix() != "LICENSE" and path.suffix not in {".py", ".json", ".md", ".yaml", ".yml", ".ps1", ".txt"}:
            continue
        sources.append((path, Path("airtop-mcp") / relative))
    sources = list({relative.as_posix(): (path, relative) for path, relative in sources}.values())
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, relative in sorted(sources, key=lambda item: item[1].as_posix()):
            archive.write(path, relative.as_posix())
    return {"path": str(output), "files": len(sources), "sha256": sha256_file(output),
            "excludes": ["AirTOp application", "authorization/license files", "machine config", "venv", "jobs", "historical reports"]}
