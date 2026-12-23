"""Configure, diagnose and package a local AirTOp MCP deployment."""
from pathlib import Path
import argparse
import json
import os
import shutil
import sys

from deployment import (VERSIONS, configure_machine, create_source_archive, default_project_root,
                        diagnose, load_config, package_root, read_release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    doctor = commands.add_parser("doctor", help="Read local release, schema and Java readiness")
    doctor.add_argument("--config", default=str(default_project_root() / "config/config.local.json"))
    doctor.add_argument("--no-java-probe", action="store_true")
    configure = commands.add_parser("configure", help="Write only project-local machine configuration, with backups")
    configure.add_argument("--root", default=str(default_project_root()))
    configure.add_argument("--source-b5")
    configure.add_argument("--source-b54")
    configure.add_argument("--runtime-b5")
    configure.add_argument("--java-b5")
    configure.add_argument("--java-b54")
    configure.add_argument("--poppler-bin")
    configure.add_argument("--python", default=sys.executable)
    configure.add_argument("--prepare-runtime", action="store_true", help="Copy B5 installation into a new project-owned runtime directory")
    configure.add_argument("--enable-b5-runtime", action="store_true", help="Enable the validated B5 subset; does not establish authorization")
    package = commands.add_parser("package", help="Build source-only ZIP without application or licenses")
    package.add_argument("--output", required=True)
    package.add_argument("--root", default=str(default_project_root()))
    args = parser.parse_args()
    if args.action == "doctor":
        result = diagnose(load_config(args.config), check_java=not args.no_java_probe)
    elif args.action == "package":
        result = create_source_archive(args.output, project=args.root)
    else:
        root = Path(args.root).resolve()
        if os.name == "nt" and root.drive.upper() == "C:":
            raise ValueError("Choose the task directory on a work drive; this setup does not create task files on C:")
        sources = {version: value for version, value in (("B5", args.source_b5), ("B54", args.source_b54)) if value}
        if not sources:
            raise ValueError("Supply at least --source-b5 or --source-b54")
        for version, source in sources.items():
            if read_release(source) != VERSIONS[version]:
                raise ValueError("Source installation does not match " + version)
        runtimes = {"B5": args.runtime_b5} if args.runtime_b5 else {}
        if args.prepare_runtime:
            if "B5" not in sources:
                raise ValueError("--prepare-runtime requires --source-b5")
            destination = Path(runtimes.get("B5", root / "runtimes/B5")).resolve()
            source = Path(sources["B5"]).resolve()
            if destination == source or source.is_relative_to(destination) or destination.is_relative_to(source):
                raise ValueError("Runtime destination must be separate from the installation tree")
            if destination.exists():
                if read_release(destination) != VERSIONS["B5"]:
                    raise ValueError("Existing runtime does not match B5; select a new directory")
            else:
                shutil.copytree(source, destination)
            runtimes["B5"] = str(destination)
        java = {version: value for version, value in (("B5", args.java_b5), ("B54", args.java_b54)) if value}
        result = configure_machine(root, sources, runtimes, java, args.enable_b5_runtime, args.poppler_bin, args.python, package_root())
        result["diagnostics"] = diagnose(load_config(result["config"]))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
