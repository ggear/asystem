###############################################################################
# Fabric management script, to be invoked by fab command
###############################################################################

import functools
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from os.path import abspath, basename, dirname, exists, expanduser, isdir, isfile, join, relpath
from typing import Any

import packaging.version
import varsubst
from fabric import task
from invoke.exceptions import Exit
from pathlib2 import Path
from varsubst.resolvers import DictResolver

FAB_SKIP_GIT = "FAB_SKIP_GIT"
FAB_SKIP_TESTS = "FAB_SKIP_TESTS"
FAB_SKIP_DELTA = "FAB_SKIP_DELTA"
FAB_SKIP_GROUP_BELOW = "FAB_SKIP_GROUP_BELOW"
FAB_SKIP_GROUP_ABOVE = "FAB_SKIP_GROUP_ABOVE"
FAB_SKIP_GROUP_ALLBUT = "FAB_SKIP_GROUP_ALLBUT"
FAB_SKIP_HOST_ALLBUT = "FAB_SKIP_HOST_ALLBUT"
FAB_FORCE_INSTALL = "FAB_FORCE_INSTALL"

if FAB_SKIP_GROUP_ALLBUT in os.environ:
    os.environ[FAB_SKIP_GROUP_BELOW] = str(int(os.environ[FAB_SKIP_GROUP_ALLBUT]) + 1)
    os.environ[FAB_SKIP_GROUP_ABOVE] = str(int(os.environ[FAB_SKIP_GROUP_ALLBUT]) - 1)


def _aliases(name, *extra, start=1):
    return list(extra) + [name[0:i] for i in range(start, len(name))]


@task(aliases=_aliases("setup", "sup"))
def setup(context):
    _setup(context)
    _clean(context)
    _pull(context)


@task(aliases=_aliases("purge", "prg", "f", start=3))
def purge(context):
    _clean(context)
    _backup(context)
    _purge(context)


@task(aliases=_aliases("backup", "bup", "a", start=2))
def backup(context):
    _clean(context)
    _backup(context)


@task(aliases=_aliases("pull", "pll", "u", start=3))
def pull(context):
    _clean(context)
    _backup(context)
    _pull(context)


@task(name="list", aliases=_aliases("list", "lst"))
def list_modules(context):
    _list(context)


@task(aliases=_aliases("generate", "gnr"))
def generate(context):
    _generate(context)


@task(aliases=_aliases("clean", "cln"))
def clean(context):
    _clean(context)


@task(default=True, aliases=_aliases("build", "bld"))
def build(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _build(context)


@task(aliases=_aliases("test", "tst"))
def test(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _build(context)
    _test_unit(context)
    _test_sys(context)


@task(aliases=_aliases("test_unit", "ut", start=6))
def test_unit(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _build(context)
    _test_unit(context)


@task(aliases=_aliases("test_sys", "st", start=6))
def test_sys(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _build(context)
    _test_sys(context)


@task(aliases=_aliases("schema", start=2))
def schema(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _schema(context)


@task(aliases=_aliases("package", "pkg"))
def package(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _build(context)
    _package(context)


@task(aliases=_aliases("execute", "ect"))
def execute(context):
    _setup(context)
    _clean(context)
    _generate(context)
    _execute(context)


@task(aliases=_aliases("deploy", "dpy"))
def deploy(context):
    _generate(context)
    _deploy(context)


@task(aliases=_aliases("release", "rls"))
def release(context):
    _setup(context)
    _clean(context)
    _release(context)


def _setup(context):
    _print_header("asystem", "setup")
    version_absolute, version_numeric, version_compact = _get_versions()
    _print_line(f"Versions:\n\tCompact: {version_compact}\n\tNumeric: {version_numeric}\n\tAbsolute: {version_absolute}\n")
    _run_local(
        context,
        'pyenv install -sv "${PYTHON_VERSION}";'
        'pyenv virtualenv "${PYTHON_VERSION}" asystem 2>/dev/null;'
        '"${PYENV_ROOT}/versions/asystem/bin/pip" install --upgrade pip >/dev/null;'
        '"${PYENV_ROOT}/versions/${PYTHON_VERSION}/bin/pip" install --upgrade --quiet'
        " pip fabric docker varsubst requests pathlib2 packaging;"
        'pyenv global "${PYTHON_VERSION}";'
        'echo "Installed python-${PYTHON_VERSION} at [${PYENV_ROOT}/versions/asystem]"',
    )
    if _run_local(context, '[[ "$(python --version)" == "Python ${PYTHON_VERSION}" ]] && echo true || echo false', hide="out").stdout.strip() != "true":
        raise Exception("Could not install python")
    _run_local(
        context,
        'goenv install -s "${GO_VERSION}" 2>&1 >/dev/null'
        ' | grep -v "both GOPATH and GOROOT are the same directory" >&2 || true;'
        'goenv use "${GO_VERSION}" --global > /dev/null;'
        "go install gotest.tools/gotestsum@latest;"
        "go install golang.org/x/tools/go/analysis/passes/modernize/cmd/modernize@latest;"
        'echo "Installed go-${GO_VERSION} at [${GOROOT}]"',
    )
    if _run_local(context, '[[ "$(go version)" == *"go${GO_VERSION}"* ]] && echo true || echo false', hide="out").stdout.strip() != "true":
        raise Exception("Could not install go")
    _run_local(
        context,
        'rustup toolchain install "${RUST_VERSION}" --profile minimal --no-self-update > /dev/null;'
        'rustup default "${RUST_VERSION}" > /dev/null;'
        'rustup component add rustfmt clippy rust-src --toolchain "${RUST_VERSION}" > /dev/null;'
        'mkdir -p "${CARGO_HOME}/bin";'
        'for tool in "$(dirname "$(rustup which rustc)")"/*;'
        ' do ln -sf "${tool}" "${CARGO_HOME}/bin/$(basename "${tool}")"; done;'
        'echo "Installed rust-${RUST_VERSION} at [${CARGO_HOME}]"',
    )
    if _run_local(context, '[[ "$(cargo --version)" == *"${RUST_VERSION}"* ]] && echo true || echo false', hide="out").stdout.strip() != "true":
        raise Exception("Could not install rust")
    _print_footer("asystem", "setup")


def _purge(context):
    _print_header("asystem", "purge")
    _run_local(context, "[ $(docker ps -a -q | wc -l) -gt 0 ] && docker rm -vf $(docker ps -a -q)", warn=True)
    _run_local(context, "[ $(docker images -a -q | wc -l) -gt 0 ] && docker rmi -f $(docker images -a -q)", warn=True)
    _run_local(context, "docker system prune --volumes -f")
    _run_local(context, "pyenv virtualenv-delete -f asystem || true")
    _run_local(context, 'for env in $(pyenv versions --bare); do [[ "$(pyenv version --bare)" != "$env" ]] && pyenv uninstall -f "$env" || true; done')
    _run_local(context, 'chmod -R u+w "$(goenv root)"/versions/* 2>/dev/null || true;rm -rf "$(goenv root)"/versions/* 2>/dev/null || true')
    _run_local(context, 'chmod -R u+w "${CARGO_HOME}" "${RUSTUP_HOME}" 2>/dev/null || true;rm -rf "${CARGO_HOME}" "${RUSTUP_HOME}"')
    _print_footer("asystem", "purge")


def _backup(context):
    _print_header("asystem", "backup")
    _run_local(
        context,
        "mkdir -p /Users/graham/Backup/asystem && "
        "find . "
        "-not -path './.git*' "
        "-not -path './.go*' "
        "-not -path './.deps*' "
        "-not -path './.idea*' "
        "-not -path './.pyenv*' "
        "-not -path '*/target/*' "
        "-type f -print0 | "
        "git check-ignore --stdin -z | tr '\\0' '\\n' "
        "> /Users/graham/Backup/asystem/.gitexternal",
        ROOT_DIR,
    )
    _run_local(context, "mkdir -p /Users/graham/Backup/asystem && rsync -vr --files-from=/Users/graham/Backup/asystem/.gitexternal . /Users/graham/Backup/asystem", ROOT_DIR)
    _print_footer("asystem", "backup")


def _pull(context):
    _print_header("asystem", "pull main")
    _run_local(context, "git pull --all")
    _print_footer("asystem", "pull main")
    _print_header("asystem", "pull dependencies")
    py_deps_dict = {}
    py_deps_nodeps = set()
    for py_deps_scope in ["prod", "dev"]:
        py_deps_name = f"py_deps_{py_deps_scope}.txt"
        _substitute_env(
            GLOBAL_ENV_PATH,
            join(ROOT_DIR, py_deps_name),
            join(ROOT_DIR, "." + py_deps_name),
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
        """.strip()
            + "\n\n",
        )
        with open(join(ROOT_DIR, "." + py_deps_name)) as py_all_file:
            for py_all_line in py_all_file:
                if py_all_line.strip() != "" and not py_all_line.strip().startswith("#") and "==" in py_all_line:
                    if py_deps_scope == "dev":
                        py_deps_nodeps.add(py_all_line.split("==")[0].strip().lower())
                    if py_all_line.split("==")[0].strip() in py_deps_dict:
                        raise Exception(f"Error parsing line [{py_all_line.strip()}] from python module file [{join(ROOT_DIR, py_deps_name)}], duplicate python module")
                    py_deps_dict[py_all_line.split("==")[0].strip()] = py_all_line.split("==")[1].strip()
    py_deps_path = join(ROOT_DIR, "py_*.txt")

    def model_py_deps(service):
        names = []
        for metadata_path in sorted(glob.glob(join(ROOT_MODULE_DIR, "rue/mlmodels/src/main/notebook/*/*/*/metadata.json"))):
            notebook_dir = dirname(metadata_path)
            model_deps_path = join(notebook_dir, "py_deps.txt")
            with open(metadata_path) as metadata_file:
                target = json.load(metadata_file)["target"]
            consumer = basename(dirname(dirname(notebook_dir)))
            if isfile(model_deps_path) and (
                (service == "mlserver" and target == {"kind": "served"}) or (service == ("mlmodels" if consumer == "example" else consumer) and target == {"kind": "embedded", "language": "python"})
            ):
                with open(model_deps_path) as model_deps_file:
                    names.extend(line.strip() for line in model_deps_file if line.strip())
        return names

    for py_mod_path in glob.glob(join(ROOT_MODULE_DIR, "*/*/*/main/python/py_deps.txt")):
        py_mod_versioned_path = join(py_mod_path.removesuffix(basename(py_mod_path)), "." + basename(py_mod_path))
        with open(py_mod_path) as py_mod_file:
            py_mod_names = [line.strip() for line in py_mod_file if line.strip() != "" and not line.strip().startswith("#")]
        with open(py_mod_versioned_path, "w") as py_mod_versioned_file:
            for py_mod_name in dict.fromkeys([*py_mod_names, *model_py_deps(py_mod_path.split("/")[-5])]):
                if py_mod_name not in py_deps_dict:
                    raise Exception(
                        f"Error parsing line [{py_mod_name}] from python module file [{py_mod_path}] or the model requirements it takes, python module version not found in file [{py_deps_path}]"
                    )
                py_mod_versioned_file.write(f"{py_mod_name}=={py_deps_dict[py_mod_name]}\n")
    _print_footer("asystem", "pull dependencies")
    _print_header("asystem", "pull dependencies install")
    _run_pinned(context, "pip install --ignore-requires-python --default-timeout=1000 -r {}".format(join(ROOT_DIR, ".py_deps_prod.txt")), ".", "python")
    _run_pinned(context, "pip install --ignore-requires-python --no-deps --default-timeout=1000 -r {}".format(join(ROOT_DIR, ".py_deps_dev.txt")), ".", "python")
    go_deps_paths = []
    rust_deps_paths = []
    pull_all_modules = os.getcwd() in [ROOT_DIR, ROOT_MODULE_DIR]
    for module in _get_modules(context, filter_changes=False):
        module_go_main_path = join(ROOT_MODULE_DIR, module, "src/main/go", _get_service(module))
        if isdir(module_go_main_path):
            go_deps_paths.append(module_go_main_path)
        module_go_test_path = join(ROOT_MODULE_DIR, module, "src/test/go", _get_service(module) + "_test")
        if isdir(module_go_test_path):
            go_deps_paths.append(module_go_test_path)
        module_rust_main_path = join(ROOT_MODULE_DIR, module, "src/main/rust", _get_service(module))
        if isfile(join(module_rust_main_path, "Cargo.toml")):
            rust_deps_paths.append(module_rust_main_path)
    for go_deps_path in go_deps_paths:
        if pull_all_modules:
            _run_pinned(context, "go get -u ./...", go_deps_path, "go")
        _run_pinned(context, "go mod download", go_deps_path, "go")
        _run_pinned(context, "go mod tidy", go_deps_path, "go")
    for rust_deps_path in rust_deps_paths:
        if pull_all_modules:
            _run_pinned(context, "cargo update", rust_deps_path, "rust")
        _run_pinned(context, "cargo fetch", rust_deps_path, "rust")
    _print_footer("asystem", "pull dependencies install")
    _generate(context, filter_changes=False, is_pull=True)
    _print_header("asystem", "pull package versions to update")
    py_deps_names = sorted({re.escape(re.sub(r"\[.*?]", "", name)) for name in py_deps_dict})
    _run_local(context, "pip list --outdated | grep -iE '^(Package|{})[[:space:]]'".format("|".join(py_deps_names)))
    for go_deps_path in go_deps_paths:
        _run_local(context, f"go list -m -u -f '{GO_OUTDATED_FORMAT}' all | awk 'NF'", go_deps_path)
    for rust_deps_path in rust_deps_paths:
        _run_local(context, f"cargo update --dry-run --verbose 2>&1 | awk '{RUST_OUTDATED_FORMAT}'", rust_deps_path)
    _print_footer("asystem", "pull package versions to update")
    _print_header("asystem", "pull package versions to check")
    _check(context, py_deps_nodeps)
    _print_footer("asystem", "pull package versions to check")


def _check(context, py_deps_nodeps):
    reported = _run_local(context, "pip check", hide="out", warn=True).stdout.strip().splitlines()
    absent = []
    conflicting = []
    unexpected = []
    for issue in [line.strip() for line in reported if line.strip()]:
        if issue.lower().startswith("no broken requirements"):
            continue
        if issue.split(" ")[0].strip().lower() not in py_deps_nodeps:
            unexpected.append(issue)
        elif "which is not installed" in issue:
            absent.append(issue)
        elif "but you have" in issue:
            conflicting.append(issue)
        else:
            unexpected.append(issue)
    _print_line("Python requirements:")
    if not absent and not conflicting and not unexpected:
        _print_line("  \u2705 [ 0] issues reported, all requirements satisfied")
        return
    if absent:
        _print_line(f"  \u2705 [{len(absent):2d}] missing dev transitive deps, noted but not required")
    if conflicting:
        _print_line(f"  \u2705 [{len(conflicting):2d}] conflicting dev transitive deps, using a prod pinned version to resolve")
        for issue in conflicting:
            _print_line(f"  \u2705      - {_check_conflict(issue)}")
    if not unexpected:
        return
    _print_line(f"  \u274c [{len(unexpected):2d}] conflicting prod deps, installed with their dependencies, so a real conflict")
    for issue in unexpected:
        _print_line(f"  \u274c      - {issue.strip()}")
    _print_failure("asystem", "pull package versions to check")
    raise Exception(f"Found [{len(unexpected)}] unexpected python requirement issues, see [pip check] output above")


def _check_conflict(issue):
    matched = re.match(r"^(\S+) (\S+) has requirement (.+), but you have (\S+) (\S+?)\.?$", issue.strip())
    if matched:
        return f"dev {matched.group(1)}=={matched.group(2)} requires {matched.group(3)}, prod pins {matched.group(4)}=={matched.group(5)}"
    matched = re.match(r"^(\S+) (\S+) requires (\S+), which is not installed\.?$", issue.strip())
    if matched:
        return f"dev {matched.group(1)}=={matched.group(2)} requires {matched.group(3)}, which is not installed"
    return issue.strip()


def _list(context):
    _print_header("asystem", "list modules")
    group_service_dict: dict[str, set[str]] = {}
    host_group_service_dict: dict[str, dict[str, dict[str, str]]] = {}
    service_depends_dict: dict[str, set[str]] = {}
    service_required_dict: dict[str, set[str]] = {}
    modules = _get_modules(context, ".group", filter_changes=False)
    services_ignored = {_get_service(module) for module in modules if _is_ignored(module)}
    for module in [module for module in modules if not _is_ignored(module)]:
        group_path = Path(join(ROOT_MODULE_DIR, module, ".group"))
        group = group_path.read_text().strip()
        service = _get_service(module)
        if group.lstrip("-").isnumeric() and int(group) >= -1:
            for _ in _get_host_labels(module):
                if group not in group_service_dict:
                    group_service_dict[group] = set()
                if service != "_":
                    group_service_dict[group].add(service)
            for host in [f"{_host} [{_get_host_metadata(_host)[0]}-{_host}, {_get_host_metadata(_host)[1]}, {_get_host_metadata(_host)[2]}]" for _host in _get_host_labels(module)]:
                if host not in host_group_service_dict:
                    host_group_service_dict[host] = {}
                if group not in host_group_service_dict[host]:
                    host_group_service_dict[host][group] = {}
                if service != "_":
                    host_group_service_dict[host][group][service] = service
                host_group_service_dict[host] = {k: v for k, v in host_group_service_dict[host].items() if len(v) > 0}
        else:
            raise Exception(f"Error in group file [{group_path}], erroneous group number [{group}]")
        if service != "_":
            for dependency in [_get_service(dependency) for dependency in _get_dependencies(context, module)[:-1] if "/" in dependency]:
                if dependency in services_ignored:
                    continue
                if service not in service_depends_dict:
                    service_depends_dict[service] = set()
                service_depends_dict[service].add(dependency)
                if dependency not in service_required_dict:
                    service_required_dict[dependency] = set()
                service_required_dict[dependency].add(service)
    _print_table("Services by group", [(group, sorted(group_service_dict[group])) for group in sorted(group_service_dict.keys())])
    host_group_rows = []
    for host in sorted(host_group_service_dict.keys()):
        if FAB_SKIP_HOST_ALLBUT not in os.environ or host.startswith(os.environ[FAB_SKIP_HOST_ALLBUT]):
            host_group_rows.append((host, None))
            host_group_rows.extend((group, sorted(host_group_service_dict[host][group].keys())) for group in sorted(host_group_service_dict[host].keys()))
    _print_table("Services by host and group", host_group_rows)
    _print_table("Services depending on module", [(service, sorted(service_depends_dict[service])) for service in sorted(service_depends_dict.keys())])
    _print_table("Services required by module", [(service, sorted(service_required_dict[service])) for service in sorted(service_required_dict.keys())])
    print("############################################################")
    _print_footer("asystem", "list modules")


def _print_table(title, rows):
    print("############################################################")
    print(f"{title}:")
    print("############################################################")
    width = max([len(label) for label, values in rows if values is not None] + [0])
    for label, values in rows:
        if values is None:
            print(f"{label}:")
        else:
            print("  {} {}".format((label + ":").ljust(width + 1), ", ".join(values)))


def _generate(context, filter_module=None, filter_changes=True, filter_host=None, is_release=False, is_pull=False, is_test=False):
    version_types = [
        "up to date",
        "to update",
        "errors",
    ]
    version_regexs = [
        r"Module \[(?P<module_path>.*:.*)\] \[INFO\].*\[(?P<version_checkedout>.*)\].*",
        r"Module \[(?P<module_path>.*:.*)\] \[WARN\].*\[(?P<version_checkedout>.*)\].*\[(?P<version_upstream>.*)\]",
        r"Module \[(?P<module_path>.*:.*)\] \[ERROR\] (?P<version_error>.*)",
    ]
    version_formats = [
        "Module [{}] is up to date with version [{}]",
        "Module [{}] requires update from version [{}] to [{}]",
        "Module [{}] threw errors determining versions: {}",
    ]
    file_image_regexs = [
        r"FROM (?P<namespace>.*)/(?P<repository>.*):(?P<version_current>.*) AS (?P<stage>image_[a-z_]+)",
        r"FROM (?P<repository>.*):(?P<version_current>.*) AS (?P<stage>image_[a-z_]+)",
    ]
    compose_image_regexs = [
        r"image: (?P<namespace>.*)/(?P<repository>.*):(?P<version_current>.*)",
        r"image: (?P<repository>.*):(?P<version_current>.*)",
    ]

    def get_docker_image_metadatas(config_path, config_regexs, config_env):
        docker_image_metadata_dicts = []
        with open(config_path) as config_file:
            for config_line in config_file:
                for config_regex in config_regexs:
                    config_match = re.match(config_regex, config_line.strip())
                    if config_match is not None:
                        docker_image_metadata_dict = {"namespace": "library", "stage": "", "skipped": False} | config_match.groupdict()
                        version_current = str(docker_image_metadata_dict.get("version_current", ""))
                        docker_image_metadata_dict["version_current"] = varsubst.varsubst(version_current, resolver=RetainNotDefinedDictResolver(config_env))
                        if not bool(docker_image_metadata_dict["skipped"]):
                            version_current = str(docker_image_metadata_dict["version_current"])
                            docker_image_metadata_version_tokens = version_current.split("-", 1)
                            docker_image_metadata_version_suffix = "$" if len(docker_image_metadata_version_tokens) == 1 else (".*-" + docker_image_metadata_version_tokens[-1] + "$")
                            if version_current == "latest":
                                docker_image_metadata_dict["version_regex"] = "latest"
                            else:
                                for config_version_regex in [
                                    r"^v([0-9]*\.[0-9]*\.[0-9]*)" + docker_image_metadata_version_suffix,
                                    r"^([0-9]*\.[0-9]*\.[0-9]*)" + docker_image_metadata_version_suffix,
                                    r"^([0-9]*\.[0-9]*)" + docker_image_metadata_version_suffix,
                                    r"^([0-9]*)" + docker_image_metadata_version_suffix,
                                ]:
                                    if re.match(config_version_regex, version_current):
                                        docker_image_metadata_dict["version_regex"] = config_version_regex
                                        break
                        if not any(
                            all(docker_image_metadata_dict.get(key) == docker_image_metadata_dedup.get(key) for key in ["namespace", "repository", "version_current"])
                            for docker_image_metadata_dedup in docker_image_metadata_dicts
                        ):
                            docker_image_metadata_dicts.append(docker_image_metadata_dict)
                        if not docker_image_metadata_dict["stage"]:
                            return docker_image_metadata_dicts
                        break
            return docker_image_metadata_dicts

    def get_docker_image_config(config_module):
        for config_path, config_regexs in [
            (join(ROOT_MODULE_DIR, config_module, "Dockerfile"), file_image_regexs),
            (join(ROOT_MODULE_DIR, config_module, "docker-compose.yml"), compose_image_regexs),
        ]:
            if exists(config_path):
                return config_path, config_regexs
        return None, None

    def get_docker_image_upstream(docker_image_metadata_dicts):
        return next((docker_image_metadata_dict for docker_image_metadata_dict in docker_image_metadata_dicts if docker_image_metadata_dict["stage"] in ["", "image_upstream"]), {})

    version_messages = {_type: [] for _type in version_types}
    module_generate_stdout = {}
    for module in _get_modules(context, filter_module=filter_module, filter_changes=filter_changes):
        _print_header(module, "generate env", host=filter_host)
        _write_env(context, module, join(ROOT_MODULE_DIR, module, "target/release") if is_release else join(ROOT_MODULE_DIR, module), filter_host=filter_host, is_release=is_release, is_test=is_test)
        _print_footer(module, "generate env", host=filter_host)
    generate_pythonpath = [dirname(abspath(__file__)), *sorted(glob.glob(join(ROOT_MODULE_DIR, "*/*/src/build/python")))]
    shared_python_paths = [relpath(path, ROOT_DIR) for path in sorted(glob.glob(join(ROOT_MODULE_DIR, "*", SHARED_MODULE_NAME, "src/build/python")))]
    model_python_path = relpath(join(ROOT_MODULE_DIR, MODEL_MODULE, "src/main/python"), ROOT_DIR)
    pyright_includes = []
    pyright_environments = []
    for module_source_path in sorted(glob.glob(join(ROOT_MODULE_DIR, "*/*/src"))):
        module_python_paths = [join(module_source_path, kind, "python") for kind in PYTHON_SOURCE_KINDS if glob.glob(join(module_source_path, kind, "python/**/*.py"), recursive=True)]
        if module_python_paths:
            module_main_path = join(module_source_path, "main/python")
            pyright_includes.extend(relpath(path, ROOT_DIR) for path in module_python_paths)
            pyright_environments.append(
                {
                    "root": relpath(module_source_path, ROOT_DIR),
                    "extraPaths": ([relpath(module_main_path, ROOT_DIR)] if isdir(module_main_path) else []) + shared_python_paths + [model_python_path, "."],
                }
            )
    pyright_includes.extend(_python_files_adopted())
    ruff_config_path = join(ROOT_DIR, "ruff.toml")
    with open(ruff_config_path) as ruff_config_file:
        ruff_config = ruff_config_file.read()
    ruff_config_pinned = re.sub(r'^required-version = ".*"$', 'required-version = "=={}"'.format(GLOBAL_ENV["RUFF_VERSION"]), ruff_config, count=1, flags=re.MULTILINE)
    if ruff_config_pinned != ruff_config:
        with open(ruff_config_path, "w") as ruff_config_file:
            ruff_config_file.write(ruff_config_pinned)
    with open(join(ROOT_DIR, "pyrightconfig.json"), "w") as pyright_config_file:
        json.dump(
            {
                "venvPath": join(expanduser("~"), ".pyenv/versions"),
                "venv": "asystem",
                "pythonVersion": ".".join(GLOBAL_ENV["PYTHON_VERSION"].split(".")[:2]),
                "pythonPlatform": "Linux",
                "include": pyright_includes,
                "exclude": ["**/__pycache__"],
                "ignore": ["**/*.ipynb"],
                "deprecateTypingAliases": True,
                "reportDeprecated": "error",
                "reportUnnecessaryCast": "error",
                "reportUnnecessaryComparison": "error",
                "reportUnnecessaryContains": "error",
                "reportUnnecessaryIsInstance": "error",
                "reportUnnecessaryTypeIgnoreComment": "error",
                "executionEnvironments": pyright_environments,
            },
            pyright_config_file,
            indent=2,
        )
        pyright_config_file.write("\n")
    for module in _get_modules(context, "src/build/python/*/generate.py", filter_changes=False):
        _print_header(module, "generate python script", host=filter_host)
        try:
            _run_local(context, "PYTHONPATH={} python -u {}/{}/src/build/python/{}/generate.py".format(":".join(generate_pythonpath), ROOT_MODULE_DIR, module, _name(module)), ROOT_DIR)
        except Exception:
            _print_failure(module, "generate python script", host=filter_host)
            raise
        _print_footer(module, "generate python script", host=filter_host)
    for module in _get_modules(context, "generate.sh", filter_changes=False):
        _print_header(module, "generate shell script", host=filter_host)
        module_generate_stdout[module] = _run_local(context, f"{ROOT_MODULE_DIR}/{module}/generate.sh {is_pull}", join(ROOT_MODULE_DIR, module)).stdout
        _print_footer(module, "generate shell script", host=filter_host)
    docker_version_env = {}
    for env_global_key, env_global_value in GLOBAL_ENV.items():
        if env_global_key.endswith(("_VERSION", "_LABEL")):
            docker_version_env["ASYSTEM_" + env_global_key] = env_global_value.removeprefix('"').removesuffix('"')
    for module in _get_modules(context, filter_changes=False):
        docker_config_path, docker_config_regexs = get_docker_image_config(module)
        docker_image_metadata = get_docker_image_upstream(get_docker_image_metadatas(docker_config_path, docker_config_regexs, docker_version_env)) if docker_config_path else {}
        if "repository" in docker_image_metadata and "version_current" in docker_image_metadata:
            docker_deps_script_path = join(ROOT_MODULE_DIR, module, "docker_deps.sh")
            docker_image = "{}{}:{}".format(
                (docker_image_metadata["namespace"] + "/") if "namespace" in docker_image_metadata and docker_image_metadata["namespace"] != "library" else "",
                docker_image_metadata["repository"],
                docker_image_metadata["version_current"],
            )
            docker_build_packages = {}
            for docker_build_packages_scope in ["base", "build"]:
                docker_deps_path = join(ROOT_MODULE_DIR, module, f"docker_deps_{docker_build_packages_scope}.txt")
                if isfile(docker_deps_path):
                    docker_build_packages[docker_build_packages_scope] = "\n    ".join([dep for dep in Path(docker_deps_path).read_text().strip().split("\n") if (dep and not dep.startswith("#"))])
                if docker_build_packages_scope not in docker_build_packages or len(docker_build_packages[docker_build_packages_scope]) == 0:
                    docker_build_packages[docker_build_packages_scope] = "bash"
            docker_build_copies = []
            docker_build_mounts = []
            for docker_build_mount in [
                (join(ROOT_MODULE_DIR, module, "src/main/go"), "/asystem/bin/go"),
                (join(ROOT_MODULE_DIR, module, "src/main/python"), "/asystem/bin/python"),
                (join(ROOT_MODULE_DIR, module, "src/main/resources/image"), "/asystem/etc"),
            ]:
                if isdir(docker_build_mount[0]):
                    docker_build_copies.append(
                        "COPY {} {}".format(
                            docker_build_mount[0].removeprefix(join(ROOT_MODULE_DIR, module) + "/").replace("src/main/resources", "target/package/main/resources") + "/.",
                            docker_build_mount[1],
                        )
                    )
                    docker_build_mounts.append("--mount type=bind,source={},target={},readonly".format(*docker_build_mount))
            if any("src/main/python" in item for item in docker_build_copies):
                docker_build_copies.append("RUN set -eux; \\\\")
                docker_build_copies.append(
                    "    [ -f /asystem/bin/python/.py_deps.txt ] && pip3 install --root-user-action ignore --break-system-packages --default-timeout=1000 --no-cache-dir -r /asystem/bin/python/.py_deps.txt; \\\\"
                )
                docker_build_copies.append("    pip3 cache purge")
            docker_build_variables = []
            for env_global_key, env_global_value in GLOBAL_ENV.items():
                if env_global_key.endswith(("_VERSION", "_LABEL")):
                    docker_build_variables.append(f"-e ASYSTEM_{env_global_key}={env_global_value.removeprefix('"').removesuffix('"')}")
            with open(docker_deps_script_path, "w+") as docker_deps_script_file:
                docker_deps_script_file.write(
                    """
#!/bin/bash
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
# shellcheck disable=SC2329
function echo_package_install_commands {{
  if command -v apt-get >/dev/null 2>&1; then
    PKG_UPDATE="apt-get update"
    PKG_BOOTSTRAP="DEBIAN_FRONTEND=noninteractive apt-get -y install bsdmainutils"
    PKG_INSTALL="DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends --allow-downgrades install"
    PKG_CLEAN="DEBIAN_FRONTEND=noninteractive apt-get clean && rm -rf /var/lib/apt/lists/*"
    package_version() {{
      local installed
      installed="$(dpkg-query -W -f='${{db:Status-Abbrev}}|${{Version}}' "$1" 2>/dev/null)" && [[ "$installed" == ii* ]] && echo "${{installed#*|}}"
    }}
  elif command -v apk >/dev/null 2>&1; then
    PKG_UPDATE="apk update"
    PKG_BOOTSTRAP="apk add --no-cache util-linux"
    PKG_INSTALL="apk add --upgrade --no-cache"
    PKG_CLEAN="(apk cache clean || true) && rm -rf /var/cache/apk/*"
    package_version() {{
      local installed
      installed="$(apk info -e -v "$1" 2>/dev/null)" && [[ "$installed" == "$1"-* ]] && echo "${{installed#"$1"-}}"
    }}
  else
    echo "Cannot identify package manager, bailing out" >&2
    exit 1
  fi
  ASYSTEM_PACKAGES_BASE=(
    {}
  )
  ASYSTEM_PACKAGES_BUILD=(
    {}
  )
  set -x

  # TODO: Use debian repo snapshots for reproducible builds on debian, detect if debian first then execute and output for Dockerfile also, paramaterise (lookup?) timestamp
  # find /etc/apt/ -type f \\( -name '*.list' -o -name '*.sources' \\) -exec sed -i -e 's|http://deb.debian.org/debian-security|https://snapshot.debian.org/archive/debian-security/20251109T121306Z|g' {{}} +
  # find /etc/apt/ -type f \\( -name '*.list' -o -name '*.sources' \\) -exec sed -i -e 's|http://deb.debian.org/debian|https://snapshot.debian.org/archive/debian/20251110T023338Z/|g' {{}} +

  eval "$PKG_UPDATE"
  eval "$PKG_BOOTSTRAP"
  for ASYSTEM_PACKAGE in "${{ASYSTEM_PACKAGES_BASE[@]}}" "${{ASYSTEM_PACKAGES_BUILD[@]}}"; do eval "$PKG_INSTALL $(printf '%q' "$ASYSTEM_PACKAGE")"; done
  set +x
  declare -A ASYSTEM_VERSIONS=()
  ASYSTEM_FAILED=()
  for ASYSTEM_PACKAGE in "${{ASYSTEM_PACKAGES_BASE[@]}}" "${{ASYSTEM_PACKAGES_BUILD[@]}}"; do
    [[ -n "${{ASYSTEM_VERSIONS[$ASYSTEM_PACKAGE]:-}}" ]] && continue
    ASYSTEM_VERSION="$(package_version "$ASYSTEM_PACKAGE")"
    if [[ -n "$ASYSTEM_VERSION" ]]; then
      ASYSTEM_VERSIONS[$ASYSTEM_PACKAGE]="$ASYSTEM_VERSION"
    elif [[ " ${{ASYSTEM_FAILED[*]}} " != *" $ASYSTEM_PACKAGE "* ]]; then
      ASYSTEM_FAILED+=("$ASYSTEM_PACKAGE")
    fi
  done
  echo ""
  if [[ ${{#ASYSTEM_FAILED[@]}} -gt 0 ]]; then
    echo "#######################################################################################" >&2
    echo "# ERROR packages not installed, so no version to pin [${{ASYSTEM_FAILED[*]}}]" >&2
    echo "#######################################################################################" >&2
    exit 1
  fi
  echo "#######################################################################################"
  echo "# Dockerfile [image_upstream] command:"
  echo "#######################################################################################" && echo ""
  echo "USER root"
  echo "RUN $PKG_UPDATE && \\\\"
  for ASYSTEM_PACKAGE in "${{ASYSTEM_PACKAGES_BASE[@]}}"; do echo "    $PKG_INSTALL $ASYSTEM_PACKAGE=${{ASYSTEM_VERSIONS[$ASYSTEM_PACKAGE]}} && \\\\"; done
  echo "    $PKG_CLEAN && \\\\"
  echo "    mkdir -p /asystem/bin && mkdir -p /asystem/etc && mkdir -p /asystem/mnt"
  echo "ENV PATH=\\${{PATH}}:/asystem/bin"
  echo ""
  echo "#######################################################################################"
  echo "# Dockerfile [image_base] command:"
  echo "#######################################################################################" && echo ""
  echo "USER root"
  echo "RUN $PKG_UPDATE && \\\\"
  for ASYSTEM_PACKAGE in "${{ASYSTEM_PACKAGES_BUILD[@]}}"; do echo "    $PKG_INSTALL $ASYSTEM_PACKAGE=${{ASYSTEM_VERSIONS[$ASYSTEM_PACKAGE]}} && \\\\"; done
  echo "    $PKG_CLEAN"
  echo ""
{}
  echo ""
  echo "#######################################################################################"
  echo "# Docker minimal image run command:"
  echo "#######################################################################################" && echo ""
  echo "docker run -it --rm --user root --entrypoint sh \\\\"
{}
  echo "    '{}'" && echo ""
  echo "#######################################################################################"
}}
export DOCKER_CLI_HINTS=false
CONTAINER_NAME="asystem_deps_bootstrap_$(basename "$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)")_$$"
trap 'docker rm -vf "$CONTAINER_NAME" >/dev/null 2>&1' EXIT
docker run --name "$CONTAINER_NAME" --user root --platform linux/{} --entrypoint sh {} -dt '{}' || exit 1
docker exec -t "$CONTAINER_NAME" sh -c 'if command -v apk >/dev/null 2>&1; then apk add --no-cache bash; elif command -v apt-get >/dev/null 2>&1; then apt-get update && apt-get -y install bash; fi' || exit 1
ASYSTEM_STATUS=0
declare -f echo_package_install_commands | sed '1,2d;$d' | docker exec -i "$CONTAINER_NAME" bash - || ASYSTEM_STATUS=1
echo "Base image shell:"
echo "#######################################################################################" && echo ""
docker exec -it {} "$CONTAINER_NAME" bash
exit "$ASYSTEM_STATUS"
                                              """.format(
                        docker_build_packages["base"],
                        docker_build_packages["build"],
                        "\n".join([f'  echo "{_cp}"' for _cp in docker_build_copies]),
                        "\n".join([f'  echo "    {_var} \\\\"' for _var in docker_build_variables]),
                        docker_image,
                        _get_host_arch(module, filter_host),
                        " ".join(docker_build_mounts),
                        docker_image,
                        " ".join(docker_build_variables),
                    ).strip()
                )
            os.chmod(docker_deps_script_path, 0o777)
            print(f"Wrote [{docker_deps_script_path}]")
    if is_pull:
        pinned_stacks = set(GLOBAL_ENV["PINNED_DEPENDENCIES"].split(","))
        version_messages["pinned"] = []

        def pinned(path):
            return re.split(r"[:/]", path)[-1] in pinned_stacks

        def report(path, current, upstream, upstream_line):
            if current == upstream:
                version_messages["up to date"].append(version_formats[0].format(path, current))
            elif not pinned(path):
                version_messages["to update"].append(version_formats[1].format(path, current, upstream))
            else:
                updates = []
                if upstream_line != current:
                    updates.append(f"minor [{upstream_line}]")
                if upstream != upstream_line:
                    updates.append(f"major [{upstream}]")
                version_messages["pinned"].append(f"Module [{path}] is pinned at version [{current}] with available {' and '.join(updates)}")

        for module in module_generate_stdout:
            for line in module_generate_stdout[module].splitlines():
                for version_regex, version_type, version_format in zip(version_regexs, version_types, version_formats, strict=True):
                    match = re.match(version_regex, line)
                    if match is not None:
                        message_type = "pinned" if version_type == "to update" and pinned(match.group("module_path")) else version_type
                        version_messages[message_type].append(version_format.format(*match.groupdict().values()))
        for module in _get_modules(context, filter_module=filter_module, filter_changes=filter_changes):
            docker_config_path, docker_config_regexs = get_docker_image_config(module)
            docker_image_metadatas = get_docker_image_metadatas(docker_config_path, docker_config_regexs, docker_version_env) if docker_config_path else []
            docker_image_version_ignores = ["windows", "alpha", "beta", "rc", "a", "0a", "0b", "b1", "b"]
            if len(docker_image_metadatas) == 0 and docker_config_path:
                version_messages["errors"].append(version_formats[2].format(module + ":unknown", f"Could not determine versions from parsed metadata { ({}) }"))
            for docker_image_metadata in docker_image_metadatas:
                if all(key in docker_image_metadata for key in ["namespace", "repository", "version_current", "version_regex", "skipped"]) and not docker_image_metadata["skipped"]:
                    docker_image_tags_command = "regctl -v error tag ls {}/{}".format(docker_image_metadata["namespace"], docker_image_metadata["repository"])
                    docker_image_tags_stdout = _run_local(context, docker_image_tags_command, hide="out").stdout
                    docker_image_tags = str(docker_image_tags_stdout).splitlines() if docker_image_tags_stdout else []
                    if len(docker_image_tags) == 0:
                        version_messages["errors"].append(version_formats[2].format(module, f"Could not determine versions from Github repository command [{docker_image_tags_command}]"))
                        continue
                    version_current = str(docker_image_metadata["version_current"])
                    version_upstream = version_upstream_line = version_current
                    if version_current != "latest":
                        version_regex = str(docker_image_metadata["version_regex"])
                        version_current_tokens = version_current.split("-", 1)
                        version_suffix = "-" + version_current_tokens[1] if len(version_current_tokens) == 2 else ""
                        version_current_match = re.match(version_regex, version_current)
                        if version_current_match is None:
                            version_messages["errors"].append(version_formats[2].format(module, f"Could not match current version [{version_current}] with regex [{version_regex}]"))
                            continue
                        version_parsed_current = version_parsed_upstream = version_parsed_upstream_line = packaging.version.parse(version_current_match.groups()[0])
                        for docker_image_version in docker_image_tags:
                            docker_image_version_core = docker_image_version.removesuffix(version_suffix) if version_suffix else docker_image_version
                            docker_image_version_match = re.match(version_regex, docker_image_version)
                            if docker_image_version_match is None or any(_ignored.lower() in docker_image_version_core.lower() for _ignored in docker_image_version_ignores):
                                continue
                            version_parsed = packaging.version.parse(docker_image_version_match.groups()[0])
                            if version_parsed >= version_parsed_upstream:
                                version_upstream, version_parsed_upstream = docker_image_version, version_parsed
                            if version_parsed.release[:-1] == version_parsed_current.release[:-1] and version_parsed >= version_parsed_upstream_line:
                                version_upstream_line, version_parsed_upstream_line = docker_image_version, version_parsed
                    report(module + ":" + str(docker_image_metadata["repository"]), version_current, version_upstream, version_upstream_line)
                elif not docker_image_metadata["skipped"]:
                    version_messages["errors"].append(
                        version_formats[2].format(module + ":" + str(docker_image_metadata.get("repository", "unknown")), f"Could not determine versions from parsed metadata {docker_image_metadata}")
                    )
        for lang, version in {
            "python": r"pyenv install --list | grep -E '^[[:space:]]*[0-9]+\.[0-9]+\.[0-9]+$' | tr -d ' '",
            "go": r"goenv install --list | grep -E '^[[:space:]]*[0-9]+\.[0-9]+\.[0-9]+$' | tr -d ' '",
            "rust": r"""curl -s https://static.rust-lang.org/dist/channel-rust-stable.toml | awk -F'"' '/^\[pkg\.rust\]$/{f=1} f&&/version/{split($2,v," "); print v[1]; exit}'""",
        }.items():
            lang_version_installed = GLOBAL_ENV[f"{lang.upper()}_VERSION"]
            lang_versions_upstream = _run_local(context, version, hide="out").stdout.split()
            if len(lang_versions_upstream) == 0:
                version_messages["errors"].append(version_formats[2].format(f"*/{lang}", f"Could not determine versions from command [{version}]"))
                continue
            lang_release_installed = packaging.version.parse(lang_version_installed).release
            report(
                f"*/{lang}",
                lang_version_installed,
                max(lang_versions_upstream, key=packaging.version.parse),
                max(
                    (_version for _version in lang_versions_upstream if packaging.version.parse(_version).release[:-1] == lang_release_installed[:-1]),
                    key=packaging.version.parse,
                    default=lang_version_installed,
                ),
            )
        version_types.insert(1, "pinned")
        for version_type in version_types:
            _print_header("asystem", f"pull versions {version_type}", host=filter_host)
            for message in sorted(version_messages[version_type]):
                print(message)
            _print_footer("asystem", f"pull versions {version_type}", host=filter_host)


def _clean(context, filter_module=None, filter_host=None):
    for module in _get_modules(context, filter_module=filter_module, filter_changes=False):
        _print_header(module, "clean transients", host=filter_host)
        find_command = f"find '{ROOT_MODULE_DIR}/{module}' -path '*/src/*/*/src/*' ! -path '*/resources/*' -name"
        _run_local(context, f"{find_command} '.DS_Store' -exec rm -rf {{}} \\+")
        _run_local(context, f"{find_command} '*.pyc' -exec rm -rf {{}} \\+")
        _run_local(context, f"{find_command} '__pycache__' -exec rm -rf {{}} \\+")
        _run_local(context, f"{find_command} '.pytest_cache' -exec rm -rf {{}} \\+")
        _run_local(context, f"{find_command} '.coverage' -exec rm -rf {{}} \\+")

        _run_local(context, f"rm -rf {ROOT_MODULE_DIR}/{module}/target")
        _print_footer(module, "clean transients", host=filter_host)


def _build_shared(context):
    """Lint and type check the shared build library, which is not a module so no module build reaches it."""
    with open(join(ROOT_DIR, "ruff.toml"), "rb") as ruff_config_file:
        ruff_required_version = tomllib.load(ruff_config_file).get("required-version")
    if ruff_required_version != "=={}".format(GLOBAL_ENV["RUFF_VERSION"]):
        raise Exit("ruff.toml required-version [{}] does not pin RUFF_VERSION [{}] from .env_fab".format(ruff_required_version, GLOBAL_ENV["RUFF_VERSION"]))
    pyright_version = _run_local(context, "pyright --version", hide="both").stdout.strip().split()[-1]
    if pyright_version != GLOBAL_ENV["PYRIGHT_VERSION"]:
        raise Exit("pyright version [{}] does not match PYRIGHT_VERSION [{}] from .env_fab".format(pyright_version, GLOBAL_ENV["PYRIGHT_VERSION"]))
    for shared_path in glob.glob(join(ROOT_MODULE_DIR, "*", SHARED_MODULE_NAME, "src/build/python")):
        shared_module = shared_path.replace(ROOT_MODULE_DIR + "/", "")
        _print_header(shared_module, "build shared")
        _print_line("Linting sources ...")
        _run_local(context, "ruff check --fix asystem/", shared_module)
        _run_local(context, "ruff format asystem/", shared_module)
        _print_line("Type checking sources ...")
        _run_local(context, f"pyright --project {ROOT_DIR} asystem/", shared_module)
        _print_footer(shared_module, "build shared")
    root_python_files = " ".join(path for path in _python_files_adopted() if not path.startswith("src/"))
    if root_python_files:
        _print_header("asystem", "build root")
        _print_line("Linting sources ...")
        _run_local(context, f"ruff check --fix {root_python_files}", ROOT_DIR)
        _run_local(context, f"ruff format {root_python_files}", ROOT_DIR)
        _print_line("Type checking sources ...")
        _run_local(context, f"pyright --project {ROOT_DIR} {root_python_files}", ROOT_DIR)
        _print_footer("asystem", "build root")


def _python_files_adopted():
    with open(join(ROOT_DIR, "ruff.toml"), "rb") as ruff_config_file:
        return [path for path in tomllib.load(ruff_config_file)["include"] if not any(token in path for token in "*?[") and isfile(join(ROOT_DIR, path))]


def _build(context, filter_module=None, filter_host=None, is_release=False):
    _build_shared(context)
    for module in _get_modules(context, filter_module=filter_module):
        _print_header(module, "build process", host=filter_host)
        _process_target(context, module, is_release)
        _print_footer(module, "build process", host=filter_host)
    for module in _get_modules(context, "src", filter_module=filter_module):
        _print_header(module, "build compile", host=filter_host)
        python_paths = " ".join(
            [f"src/{kind}/python/" for kind in PYTHON_SOURCE_KINDS if isdir(join(ROOT_MODULE_DIR, module, "src", kind, "python"))]
            + [relpath(join(ROOT_DIR, path), join(ROOT_MODULE_DIR, module)) for path in _python_files_adopted() if path.startswith(f"src/{module}/")]
        )
        if python_paths:
            _print_line("Linting sources ...")
            _run_local(context, f"ruff check --fix {python_paths}", module)
            _run_local(context, f"ruff format {python_paths}", module)
            _print_line("Type checking sources ...")
            _run_local(context, f"pyright --project {ROOT_DIR} {python_paths}", module)
        notebook_paths = " ".join(relpath(path, join(ROOT_MODULE_DIR, module)) for path in sorted(glob.glob(join(ROOT_MODULE_DIR, module, "src/main/notebook/*/*/*/*.ipynb"))))
        model_paths = " ".join(relpath(path, join(ROOT_MODULE_DIR, module)) for path in sorted(glob.glob(join(ROOT_MODULE_DIR, module, "src/main/notebook/*/*/*/model.py"))))
        if model_paths:
            _print_line("Linting models ...")
            _run_local(context, f"ruff check --fix {model_paths}", module)
            _run_local(context, f"ruff format {model_paths}", module)
        if notebook_paths:
            _print_line("Linting notebooks ...")
            _run_local(context, f"ruff check --fix {notebook_paths}", module)
            _run_local(context, f"ruff format {notebook_paths}", module)
            model_python_path = join(ROOT_MODULE_DIR, MODEL_MODULE, "src/main/python")
            _run_local(context, f"PYTHONPATH={model_python_path} python -W ignore -m mlmodels notebook --fix {notebook_paths}", module)
            workspace_paths = " ".join(relpath(path, join(ROOT_MODULE_DIR, module)) for path in sorted(glob.glob(join(ROOT_MODULE_DIR, module, "src/main/notebook/*/*/*/"))))
            _run_local(context, f"PYTHONPATH={model_python_path} python -W ignore -m mlmodels workspace {workspace_paths}", module)
        if isfile(join(ROOT_MODULE_DIR, module, "src/setup.py")):
            _run_local(context, "python setup.py sdist", join(module, "target/package"))
        module_go_main_path = join(ROOT_MODULE_DIR, module, "src/main/go", _get_service(module))
        if isdir(module_go_main_path):
            _run_local(context, "go mod tidy", module_go_main_path)
            _run_local(context, "go mod download", module_go_main_path)
            _run_local(context, "go generate ./...", module_go_main_path)
            _print_line("Linting sources ...")
            _run_local(context, "gofmt -l -w .", module_go_main_path)
            _run_local(context, "modernize -fix ./...", module_go_main_path)
            _run_local(context, "go vet -printf.funcs=derivedf,derivedInertf ./...", module_go_main_path)
            _run_local(
                context,
                "GOCACHE={} GOBIN={} go build -o {}".format(
                    join(ROOT_MODULE_DIR, module, "target/go/cache"),
                    join(ROOT_MODULE_DIR, module, "target/go/bin"),
                    join(ROOT_MODULE_DIR, module, "target/go/bin/"),
                ),
                module_go_main_path,
            )
            _run_local(context, "chmod -R 777 $GOPATH", module_go_main_path)
        module_go_test_path = join(ROOT_MODULE_DIR, module, "src/test/go", _get_service(module) + "_test")
        if isdir(module_go_test_path):
            _run_local(context, "go mod tidy", module_go_test_path)
            _run_local(context, "go mod download", module_go_test_path)
        module_rust_main_path = join(ROOT_MODULE_DIR, module, "src/main/rust", _get_service(module))
        if isfile(join(module_rust_main_path, "Cargo.toml")):
            module_rust_target = join(ROOT_MODULE_DIR, module, "target/rust")
            _print_line("Linting sources ...")
            _run_local(context, "cargo fmt", module_rust_main_path)
            _run_local(
                context,
                f"CARGO_TARGET_DIR={module_rust_target} cargo clippy --workspace --all-targets -- -D warnings -W clippy::pedantic "
                "-A clippy::missing_errors_doc -A clippy::must_use_candidate "
                "-A clippy::cast_possible_truncation -A clippy::cast_sign_loss -A clippy::cast_possible_wrap "
                "-A clippy::float_cmp -A clippy::too_many_lines -A clippy::unused_self -A clippy::struct_excessive_bools -A clippy::assert_is_empty",
                module_rust_main_path,
            )
            _run_local(context, f"CARGO_TARGET_DIR={module_rust_target} cargo build", module_rust_main_path)
        _print_footer(module, "build compile", host=filter_host)


def _test_unit(context, filter_module=None):
    _test_models(context, "unittest", filter_module=filter_module)
    for module in _get_modules(context, "src/test/python/unit/unit_test.py", filter_module=filter_module):
        _print_header(module, "unit test")
        _print_line("Running unit tests ...")
        _run_external(
            "python -u unit_test.py 2>&1",
            join(module, "src/test/python/unit"),
        )
        _print_footer(module, "unit test")
    for module in _get_modules(context, "src/main/go", filter_module=filter_module):
        if not isdir(join(ROOT_MODULE_DIR, module, "src/main/go", _get_service(module))):
            continue
        _print_header(module, "unit test")
        _print_line("Running unit tests ...")
        _run_external(
            "GOCACHE={} GOBIN={} echo \"\"; set -o pipefail && gotestsum --format-hide-empty-pkg --format short-verbose --no-color=false ./... | grep -v 'EMPTY' 2>&1 | cat".format(
                join(ROOT_MODULE_DIR, module, "target/go/cache"),
                join(ROOT_MODULE_DIR, module, "target/go/bin"),
            ),
            join(module, f"src/main/go/{_get_service(module)}"),
        )
        _print_footer(module, "unit test")
    for module in _get_modules(context, "src/main/rust", filter_module=filter_module):
        module_rust_main_path = join(ROOT_MODULE_DIR, module, "src/main/rust", _get_service(module))
        if not isfile(join(module_rust_main_path, "Cargo.toml")):
            continue
        _print_header(module, "unit test")
        _print_line("Running unit tests ...")
        _run_external(
            "set -o pipefail && cargo test",
            join(module, f"src/main/rust/{_get_service(module)}"),
            env_overrides={"CARGO_TARGET_DIR": join(ROOT_MODULE_DIR, module, "target/rust")},
        )
        _print_footer(module, "unit test")


def _package(context, filter_module=None, filter_host=None, is_release=False):
    for module in _get_modules(context, "Dockerfile", filter_module=filter_module):
        _print_header(module, "package", host=filter_host)
        is_native = filter_host is None and not is_release and _get_env(join(ROOT_MODULE_DIR, module, ".env")).get("SERVICE_LOCAL_RUNTIME") == "native"
        host_arch = os.uname().machine if is_native else _get_host_arch(module, filter_host)
        build_args = ""
        for env_global_key, env_global_value in GLOBAL_ENV.items():
            if env_global_key.endswith(("_VERSION", "_LABEL")):
                build_args += "\\\n    --build-arg ASYSTEM_{}={} ".format(env_global_key, env_global_value.removeprefix('"').removesuffix('"'))
        if isfile(join(ROOT_MODULE_DIR, module, "src/build/resources/model.sh")):
            build_args += _run_local(context, "src/build/resources/model.sh docker-args", module, hide="out").stdout.strip()
        docker_image_build_start_time = time.time()
        _run_local(context, f"docker buildx build . --progress=plain --platform linux/{host_arch} --output type=docker --tag {_name(module)}:{_get_versions()[0]} {build_args}", module)
        docker_image_build_time = int((time.time() - docker_image_build_start_time) / 60)
        docker_image_size = _run_local(context, f"docker image ls --format json {_name(module)}:{_get_versions()[0]} | jq -r .Size", module, hide="out").stdout.strip()
        print("\n############################################################")
        print(f"Docker image build complete in [{docker_image_build_time}m] with size [{docker_image_size}]")
        print("############################################################\n")
        _print_footer(module, "package", host=filter_host)


def _schema(context, filter_module=None):
    for dialect in ("influxdb", "mariadb", "postgres", "vernemq"):
        schema_dir = join("src/build/resources/schema", dialect)
        for module in _get_modules(context, join(schema_dir, "describe.sh"), filter_module=filter_module):
            _print_header(module, "schema")
            for script in ("describe", "verify"):
                if not isfile(join(ROOT_MODULE_DIR, module, schema_dir, f"{script}.sh")):
                    continue
                _print_line(f"Running [{dialect}] {script} ...")
                try:
                    _run_local(context, f"./{script}.sh", join(module, schema_dir))
                except Exception:
                    _print_failure(module, "schema")
                    raise
            _print_footer(module, "schema")


def _test_models(context, verb, filter_module=None):
    for module in _get_modules(context, "src/build/resources/model.sh", filter_module=filter_module):
        _print_header(module, f"model {verb}")
        _run_local(context, f"src/build/resources/model.sh {verb}", module)
        _print_footer(module, f"model {verb}")


def _test_sys(context, filter_module=None):
    _test_models(context, "systest", filter_module=filter_module)
    for module in _get_modules(context, "src/test/*/system", filter_module=filter_module):
        _up_module(context, module, is_test=True)
        if isfile(join(ROOT_MODULE_DIR, module, "Dockerfile")) and not isfile(join(ROOT_MODULE_DIR, module, "docker-compose.yml")):
            _package(context, filter_module=module)
        _print_header(module, "system test")
        install_local_path = join(ROOT_MODULE_DIR, module, "install_local.sh")
        if isfile(install_local_path):
            _run_local(context, "./install_local.sh", module)
        test_exit_code = 1
        if isfile(join(ROOT_MODULE_DIR, module, "src/test/python/system/system_test.py")):
            test_exit_code = _run_local(context, "python system_test.py", join(module, "src/test/python/system"), warn=True).exited
        else:
            print("Could not find test to run")
        if test_exit_code != 0:
            _dump_logs_module(context, module)
        _down_module(context, module)
        if test_exit_code != 0:
            _print_line("Tests ... failed")
            _run_local(context, "false")
        _print_footer(module, "system test")


def _execute(context):
    for module in _get_modules(context, "docker-compose.yml"):
        _up_module(context, module, up_this=False)
        _print_header(module, "execute")

        def _server_stop(*_, _module=module):
            _down_module(context, _module)

        signal.signal(signal.SIGINT, _server_stop)
        install_local_path = join(ROOT_MODULE_DIR, module, "install_local.sh")
        if isfile(install_local_path):
            _run_local(context, "./install_local.sh", module)
        _run_local(context, f"echo && echo 'Connect to docker container: docker exec -it {_get_service(module)} bash' && echo", module)
        _run_local(context, f"docker compose --ansi never -p {_get_service(module)} up --force-recreate --remove-orphans", module)
        _print_footer(module, "execute")
        break


def _deploy(context):
    for module in _get_modules(context, "deploy.sh"):
        _print_header(module, "deploy")
        _run_local(context, "./deploy.sh", module)
        _print_footer(module, "deploy")


def _release_models(context, module):
    model_python_path = join(ROOT_MODULE_DIR, MODEL_MODULE, "src/main/python")
    for slot_manifest in sorted(glob.glob(join(ROOT_MODULE_DIR, module, "src/build/resources/model/*/project.json"))):
        _print_line("Checking release model ...")
        slot = relpath(dirname(slot_manifest), join(ROOT_MODULE_DIR, module))
        _run_local(context, f"PYTHONPATH={model_python_path} python -W ignore -m mlmodels check-release {slot} --source-dir {ROOT_MODULE_DIR}", module)
    if isfile(join(ROOT_MODULE_DIR, module, "src/build/resources/model.sh")):
        _print_line("Releasing models ...")
        _run_local(context, f"src/build/resources/model.sh release {_get_versions_next()[0]}", module)


def _release(context):
    modules = _get_modules(context)
    for release_module in modules:
        if FAB_SKIP_TESTS not in os.environ:
            _generate(context, filter_module=release_module)
            _build(context, filter_module=release_module)
            _test_unit(context, filter_module=release_module)
            _test_sys(context, filter_module=release_module)
    for release_module in modules:
        _release_models(context, release_module)
    _get_versions_next_release()
    if FAB_SKIP_GIT not in os.environ:
        print("Tagging repository ...")
        _run_local(
            context, f"git add -A && git commit -m 'Update asystem-{_get_versions()[0]}' && git tag -a {_get_versions()[0]} -m 'Release asystem-{_get_versions()[0]}'", env={"HOME": os.environ["HOME"]}
        )
    for release_module in modules:
        for host in _get_hosts(release_module):
            if FAB_SKIP_HOST_ALLBUT not in os.environ or os.environ[FAB_SKIP_HOST_ALLBUT] == get_host_label(host):
                _clean(context, filter_module=release_module, filter_host=host)
                _generate(context, filter_module=release_module, filter_host=host, is_release=True)
                _build(context, filter_module=release_module, filter_host=host, is_release=True)
                _package(context, filter_module=release_module, filter_host=host, is_release=True)
                _print_header(release_module, "release", host=host)
                host_up = True
                ssh_pass: str | None = None
                try:
                    ssh_pass = _ssh_pass(context, host)
                except Exception as exception:
                    print(exception)
                    host_up = False
                group_path = Path(join(ROOT_MODULE_DIR, release_module, ".group"))
                if group_path.exists() and group_path.read_text().strip().isnumeric() and int(group_path.read_text().strip()) >= 0 and host_up and ssh_pass is not None:
                    _run_local(context, "mkdir -p target/release", release_module)
                    _run_local(context, "cp -rvfp docker-compose.yml target/release", release_module, hide="err", warn=True)
                    if isfile(join(ROOT_MODULE_DIR, release_module, "Dockerfile")):
                        file_image = f"{_name(release_module)}-{_get_versions()[0]}.tar.gz"
                        print(f"docker -> target/release/{file_image}")
                        _run_local(context, f"docker image save {_name(release_module)}:{_get_versions()[0]} | pigz -9 > {file_image}", join(release_module, "target/release"))
                    if glob.glob(join(ROOT_MODULE_DIR, release_module, "target/package/main/resources/*")):
                        _run_local(context, "cp -rvfp target/package/main/resources/. target/release", release_module)
                    _run_local(context, "mkdir -p target/release/data", release_module)
                    _run_local(context, "mkdir -p target/release/image", release_module)
                    module_go_main_path = join(ROOT_MODULE_DIR, release_module, "src/main/go", _get_service(release_module))
                    if isdir(module_go_main_path):
                        target_arch = _get_host_metadata(get_host_label(host))[1]
                        if target_arch == "x86_64":
                            target_arch = "amd64"
                        target_os = _get_host_metadata(get_host_label(host))[3]
                        module_go_bin = join(ROOT_MODULE_DIR, release_module, "target/release")
                        _run_local(context, f"mkdir -p {module_go_bin}", release_module)
                        _run_local(
                            context,
                            "GOOS={} GOARCH={} GOCACHE={} GOBIN={} go build -o {}".format(
                                target_os,
                                target_arch,
                                join(ROOT_MODULE_DIR, release_module, "target/go/cache"),
                                module_go_bin,
                                module_go_bin,
                            ),
                            module_go_main_path,
                        )
                    Path(join(ROOT_MODULE_DIR, release_module, "target/release/hosts")).write_text("\n".join([f"{_get_host_metadata(host)[0]}-{host}" for host in HOSTS]) + "\n")
                    if glob.glob(join(ROOT_MODULE_DIR, release_module, "target/package/install*")):
                        _run_local(context, "cp -rvfp target/package/install* target/release", release_module)
                    else:
                        _run_local(context, "touch target/release/install.sh", release_module)
                    install = f"{INSTALL_DIR}/{_get_service(release_module)}/{_get_versions()[0]}"
                    print(f"Copying release to {host} ... ")
                    _run_local(context, f"{ssh_pass}ssh -q root@{host}.local 'rm -rf {install} && mkdir -p {install}'")
                    _run_local(context, f"{ssh_pass}scp -qpr target/release/.  root@{host}.local:{install}", release_module)
                    print(f"Installing release to {host} ... ")
                    _run_local(context, f"{ssh_pass}ssh -q root@{host}.local 'chmod +x {install}/install.sh && {install}/install.sh install{' force' if FAB_FORCE_INSTALL in os.environ else ''} 2>&1'")
                    _run_local(context, f"{ssh_pass}ssh -q root@{host}.local 'rm -f {install}/../latest && ln -sfv {install} {install}/../latest'")
                    _run_local(context, f"{ssh_pass}ssh -q root@{host}.local 'docker system prune --volumes -f'", hide="err", warn=True)
                    _run_local(
                        context,
                        f"{ssh_pass}ssh -q root@{host}.local "
                        f'\'cd $(dirname {install}) && keep="$(basename "$(readlink latest)")" && '
                        'running="$(find /proc/[0-9]*/exe /proc/[0-9]*/fd -maxdepth 1 -type l -printf "%l\\n" 2>/dev/null || true)" && '
                        'find . -maxdepth 1 -mindepth 1 -type d -name "[0-9]*.[0-9]*.[0-9]*" ! -name "$keep" | sed "s|^\\./||" | '
                        'sort -t. -k1,1n -k2,2n -k3,3n | sed "\\$d" | '
                        'while read -r old; do printf "%s\\n" "$running" | grep -qF "$PWD/$old/" || rm -rf "$old"; done\'',
                        hide="err",
                        warn=True,
                    )
                else:
                    print("Module ignored")
                _print_footer(release_module, "release", host=host)
    _get_versions_next_snapshot()
    if FAB_SKIP_GIT not in os.environ:
        print("Pushing repository ...")
        _run_local(context, f"git add -A && git commit -m 'Update asystem-{_get_versions()[0]}' && git push --all && git push origin --tags", env={"HOME": os.environ["HOME"]})


def _name(module):
    return basename(module)


def _get_module_paths(context):
    module_paths = {}
    for module_path in _run_local(context, f"find {ROOT_MODULE_DIR} -not -path '{ROOT_MODULE_DIR}/.*' -type d -mindepth 2 -maxdepth 2", hide="out").stdout.strip().split("\n"):
        module_path_elements = module_path.split("/")
        module_paths[module_path_elements[-1]] = f"{module_path_elements[-2]}/{module_path_elements[-1]}"
    return module_paths


def get_modules_by_hosts(filter_path=None, filter_module=None, filter_host_type=None):
    modules = {}
    for module_path in glob.glob(join(ROOT_MODULE_DIR, "*/*" if filter_module is None else filter_module)):
        group_path = Path(join(module_path, ".group"))
        if (
            basename(module_path) != SHARED_MODULE_NAME
            and isfile(group_path)
            and group_path.read_text().strip().isdigit()
            and int(group_path.read_text().strip()) >= 0
            and (filter_path is None or glob.glob(f"{module_path}/{filter_path}*"))
        ):
            module = module_path.replace(dirname(dirname(module_path)) + "/", "")
            for host in _get_hosts(module, filter_host_type):
                if host not in modules:
                    modules[host] = []
                modules[host].append(_get_service(module))
    return modules


def _get_modules(context, filter_path=None, filter_module=None, filter_changes=True, filter_groups=True):
    working_modules = []
    if filter_module is None:
        filter_changes = (
            filter_changes
            if (FAB_SKIP_DELTA not in os.environ and FAB_SKIP_GROUP_BELOW not in os.environ and FAB_SKIP_GROUP_ABOVE not in os.environ and FAB_SKIP_HOST_ALLBUT not in os.environ)
            else False
        )
        working_dirs = _run_local(context, "pwd", hide="out").stdout.strip().split("/")
        root_dir_index = working_dirs.index("asystem")
        if "src" not in working_dirs or working_dirs.index("src") == (len(working_dirs) - 1):
            working_modules.extend(
                module_tmp.replace("src/", "")
                for module_tmp in glob.glob("{}*/*".format("src/" if "src" not in working_dirs else ""))
                if isdir(module_tmp) and (not filter_changes or _run_local(context, f"git status --porcelain {module_tmp}", ROOT_DIR, hide="out").stdout)
            )
        else:
            if (root_dir_index + 3) < len(working_dirs):
                working_modules.append(working_dirs[root_dir_index + 2] + "/" + working_dirs[root_dir_index + 3])
            else:
                working_modules.extend(f"{working_dirs[root_dir_index + 2]}/{nested_module}" for nested_module in glob.glob("*") if isdir(nested_module))
        working_modules[:] = [module for module in working_modules if filter_path is None or glob.glob(f"{ROOT_MODULE_DIR}/{module}/{filter_path}*")]
    else:
        working_modules.extend(
            module_path.replace(ROOT_MODULE_DIR + "/", "")
            for module_path in glob.glob(f"{ROOT_MODULE_DIR}/{filter_module}")
            if isdir(module_path) and (filter_path is None or glob.glob(f"{module_path}/{filter_path}"))
        )
    working_modules[:] = [module for module in working_modules if _name(module) != SHARED_MODULE_NAME]
    grouped_modules = {}
    for module in working_modules:
        group_path = Path(join(ROOT_MODULE_DIR, module, ".group"))
        group = int(group_path.read_text().strip()) if group_path.exists() else -1
        if not filter_groups or (
            (FAB_SKIP_GROUP_BELOW not in os.environ or int(os.environ[FAB_SKIP_GROUP_BELOW]) > group)
            and (FAB_SKIP_GROUP_ABOVE not in os.environ or int(os.environ[FAB_SKIP_GROUP_ABOVE]) < group)
            and (FAB_SKIP_HOST_ALLBUT not in os.environ or os.environ[FAB_SKIP_HOST_ALLBUT] in _get_host_labels(module))
        ):
            if group not in grouped_modules:
                grouped_modules[group] = [module]
            else:
                grouped_modules[group].append(module)
    sorted_modules = []
    for group in sorted(grouped_modules):
        sorted_modules.extend(grouped_modules[group])
    module_name_locale = [f"{_get_service(module)}:{_get_host_metadata(_get_host(module))[2]}" for module in sorted_modules]
    module_name_locale_duplicates = [_module_service for _module_service in set(module_name_locale) if module_name_locale.count(_module_service) > 1]
    if len(module_name_locale_duplicates) > 0:
        raise Exception(f"Non-unique service name:locale {module_name_locale_duplicates} detected in module definitions")
    return sorted_modules


def _ssh_pass(context, host):
    ssh_prefix = (
        "sshpass -f /Users/graham/.ssh/.password "
        if _run_local(context, f"ssh -q -o StrictHostKeyChecking=no -o PasswordAuthentication=no -o BatchMode=yes -o ConnectTimeout=1 root@{host}.local exit", hide="err", warn=True).exited > 0
        else ""
    )
    if _run_local(context, f"{ssh_prefix}ssh -q -o ConnectTimeout=1 root@{host}.local 'echo Connected to {host}'", hide="err", warn=True).exited > 0:
        raise Exception(f"Error connecting to server via [{ssh_prefix}ssh -q root@{host}]")
    return ssh_prefix


def _get_host_metadata(host):
    return HOSTS[host]


def _get_host_arch(module, filter_host=None):
    host = _get_host(module) if filter_host is None else get_host_label(filter_host)
    return _get_host_metadata(host)[1]


def get_host_index(host):
    metadata = _get_host_metadata(host)
    return int(metadata[5]) if len(metadata) > 5 and metadata[5].strip().isnumeric() else None


def _get_service(module):
    return module.split("/")[1]


def _get_host(module):
    return _get_host_labels(module)[0]


def get_host_label(host):
    return host.split("-")[1]


def _get_host_labels(module):
    if not module:
        return []
    labels = module.split("/")[0].split("_")
    if labels == ["all"]:
        labels = sorted(label for label, metadata in HOSTS.items() if metadata[4] != "ignore")
    return labels


def _get_hosts(module, filter_host_type=None):
    hosts = []
    for host in _get_host_labels(module):
        metadata = _get_host_metadata(host)
        if filter_host_type is None or filter_host_type == metadata[4]:
            hosts.append(metadata[0] + "-" + host)
    return hosts


def _is_ignored(module):
    group_path = Path(join(ROOT_MODULE_DIR, module, ".group"))
    group = group_path.read_text().strip() if group_path.is_file() else ""
    return group.lstrip("-").isnumeric() and int(group) == -1


def _get_dependencies(context, module):
    run_deps = []
    run_deps_path = join(ROOT_MODULE_DIR, module, "run_deps.txt")
    module_paths = _get_module_paths(context)
    if isfile(run_deps_path):
        with open(run_deps_path) as run_deps_file:
            for run_dep in run_deps_file:
                run_dep = run_dep.strip()
                if run_dep != "" and not run_dep.startswith("#"):
                    run_deps.append(module_paths.get(run_dep, run_dep))
    return run_deps + [module]


def _write_env(context, module, working_path=".", filter_host=None, is_release=False, is_test=False):
    service = _get_service(module)
    version_absolute, version_numeric, version_compact = _get_versions()
    lines = [f"ASYSTEM_{env_global_key}={env_global_value}" for env_global_key, env_global_value in GLOBAL_ENV.items() if env_global_key.endswith(("_VERSION", "_LABEL"))]
    lines += [
        "",
        f"SERVICE_NAME={service}",
        f"SERVICE_VERSION_ABSOLUTE={version_absolute}",
        "SERVICE_VERSION_PEP440={}".format(version_absolute.replace("-SNAPSHOT", ".dev1")),
        "SERVICE_VERSION_SEMANTIC={}".format(version_absolute.replace("-SNAPSHOT", "-dev.1")),
        f"SERVICE_VERSION_NUMERIC={version_numeric}",
        f"SERVICE_VERSION_COMPACT={version_compact}",
        "SERVICE_RESTART={}".format("always" if is_release else "no"),
        "SERVICE_LOCAL_RUNTIME=emulated",
        "SERVICE_DATA_DIR={}".format(f"{HOME_DIR}/{service}/{version_absolute}" if is_release else f"{ROOT_MODULE_DIR}/{module}/target/runtime-system"),
        "SERVICE_FORM_FACTOR={}".format(_get_host_metadata(get_host_label(filter_host))[4] if (is_release and filter_host is not None) else "server"),
    ]
    content = "\n".join(lines) + "\n"
    _run_local(context, "dscacheutil -flushcache")
    host_ip_dev = _run_local(context, '[[ $(ipconfig getifaddr en0) != "" ]] && ipconfig getifaddr en0 || ipconfig getifaddr en1', hide="out").stdout.strip()
    host_name_dev = "host.docker.internal"
    for dependency in _get_dependencies(context, module):
        host_ips_prod = []
        host_names_prod = _get_hosts(dependency) if _name(module) != _name(dependency) or filter_host is None else [filter_host]
        for host in host_names_prod:
            host_ip = _run_local(context, f"dig +short {host}", hide="out").stdout.strip()
            if host_ip == "":
                host_ip = "127.0.1.1"
            elif host_ip == "127.0.1.1":
                host_ip = "10.0.0.1"
            else:
                host_ip = "10.0.2." + host_ip.split(".")[3]
            host_ips_prod.append(host_ip)
        host_ip_prod = ",".join(host_ips_prod)
        host_name_prod = ",".join(host_names_prod)
        dependency_service = _get_service(dependency).upper()
        dependency_domain = f"{dependency_service.lower()}.local.janeandgraham.com"
        content += (
            "\n".join(
                [
                    "",
                    f"{dependency_service}_IP={host_ip_prod if is_release else host_ip_dev}",
                    f"{dependency_service}_HOST={host_name_prod if is_release else host_name_dev}",
                    f"{dependency_service}_SERVICE={dependency_domain if is_release else host_name_dev}",
                    f"{dependency_service}_IP_PROD={host_ip_prod}",
                    f"{dependency_service}_HOST_PROD={host_name_prod}",
                    f"{dependency_service}_SERVICE_PROD={dependency_domain}",
                ]
            )
            + "\n"
        )
        for dependency_env_file in [".env_all", ".env_prod" if is_release else (".env_test" if is_test else ".env_exec"), ".env_all_key"]:
            dependency_env_path = f"{ROOT_MODULE_DIR}/{dependency}/{dependency_env_file}"
            if isfile(dependency_env_path):
                content += Path(dependency_env_path).read_text()
    env_path = join(working_path, ".env")
    os.makedirs(working_path, exist_ok=True)
    Path(env_path).write_text(content)
    _substitute_env(env_path, env_path, env_path)


def _get_env(env_path):
    env = {}
    if isfile(env_path):
        with open(env_path) as env_file:
            for env_line in env_file:
                env_line = env_line.strip().replace("export ", "").rstrip()
                if "=" in env_line and not env_line.startswith("#"):
                    env_key, env_value = env_line.split("=", 1)
                    env[env_key] = env_value.strip('"')
    return env


def _substitute_env(env_path, source_path, destination_path, header=None):
    env = _get_env(env_path)
    env.update(GLOBAL_ENV)
    env.pop("USER", None)
    env.pop("HOME", None)
    env.pop("PATH", None)
    print(f". {env_path} && envsubst {source_path}->{destination_path}")
    os.makedirs(dirname(destination_path), exist_ok=True)
    Path(destination_path).write_text(("" if header is None else header) + varsubst.varsubst(Path(source_path).read_text(), resolver=RetainNotDefinedDictResolver(env)))


def _process_target(context, module, is_release=False):
    _run_local(context, "mkdir -p target/package && cp -rvfp src/* install* target/package", module, hide="err", warn=True)
    package_resource_path = join(ROOT_MODULE_DIR, module, "src/resources.txt")
    if isfile(package_resource_path):
        with open(package_resource_path) as package_resource_file:
            for package_resource in package_resource_file:
                package_resource = package_resource.strip()
                if package_resource != "" and not package_resource.startswith("#"):
                    package_resource = package_resource.replace("../install", "install")
                    package_resource_source = (
                        ROOT_DIR if package_resource == "install.sh" and not isfile(join(ROOT_MODULE_DIR, module, package_resource)) else join(ROOT_MODULE_DIR, module, "target/package")
                    )
                    _substitute_env(
                        join(ROOT_MODULE_DIR, module, "target/release/.env" if is_release else ".env"),
                        join(package_resource_source, package_resource),
                        join(ROOT_MODULE_DIR, module, "target/package", package_resource),
                    )
                    if is_release:
                        if package_resource.endswith((".html", ".css")):
                            _run_local(
                                context,
                                "html-minifier --collapse-whitespace --remove-comments --remove-optional-tags"
                                " --remove-redundant-attributes --remove-script-type-attributes --remove-tag-whitespace"
                                f" --use-short-doctype --minify-css true --minify-js true {package_resource} > {package_resource}.new && mv {package_resource}.new {package_resource}",
                                join(module, "target/package"),
                            )
                        elif package_resource.endswith(".js"):
                            _run_local(context, f"uglifyjs {package_resource} -c -m > {package_resource}.new && mv {package_resource}.new {package_resource}", join(module, "target/package"))


def _up_module(context, module, up_this=True, is_test=False):
    if isfile(join(ROOT_MODULE_DIR, module, "docker-compose.yml")):
        for run_dep in _get_dependencies(context, module):
            if isfile(join(ROOT_MODULE_DIR, run_dep, "docker-compose.yml")):
                _clean(context, filter_module=run_dep)
                _generate(context, filter_module=run_dep, is_test=is_test)
                _build(context, filter_module=run_dep)
                _package(context, filter_module=run_dep)
                _print_header(run_dep, "run prepare")
                _run_local(context, "mkdir -p target/runtime-system", run_dep)
                dir_config = join(ROOT_MODULE_DIR, run_dep, "target/package/main/resources/data")
                if isdir(dir_config) and len(os.listdir(dir_config)) > 0:
                    _run_local(context, f"cp -rvfp $(find {dir_config} -mindepth 1 -maxdepth 1) target/runtime-system", run_dep)
                _print_footer(run_dep, "run prepare")
                if run_dep != module or up_this:
                    _print_header(run_dep, "run")
                    _run_local(context, "docker compose --ansi never up --force-recreate --remove-orphans -d", run_dep)
                    _print_footer(run_dep, "run")


def _dump_logs_module(context, module):
    if isfile(join(ROOT_MODULE_DIR, module, "docker-compose.yml")):
        _print_line("Dumping container logs (system test failed) ...")
        for run_dep in _get_dependencies(context, module):
            if isfile(join(ROOT_MODULE_DIR, run_dep, "docker-compose.yml")):
                _print_header(run_dep, "logs")
                _run_local(context, "docker compose --ansi never ps -a", run_dep, warn=True)
                _run_local(context, "docker compose --ansi never logs --tail=200 --timestamps --no-color", run_dep, warn=True)
                _print_footer(run_dep, "logs")


def _down_module(context, module, down_this=True):
    if isfile(join(ROOT_MODULE_DIR, module, "docker-compose.yml")):
        _print_line("Stopping servers ...")
        for run_dep in reversed(_get_dependencies(context, module)):
            if isfile(join(ROOT_MODULE_DIR, run_dep, "docker-compose.yml")) and (run_dep != module or down_this):
                _run_local(context, "docker compose --ansi never down --volumes --rmi all --remove-orphans", run_dep)


def _run_local(context, command, working=".", **kwargs):
    with context.cd(join("./" if working == "." else ROOT_MODULE_DIR, working)):
        return context.run(f". {GLOBAL_ENV_PATH} && {command}", **kwargs)


def _run_pinned(context, command, working, toolchain):
    try:
        return _run_local(context, command, working)
    except Exception:
        variable, releases = TOOLCHAINS[toolchain]
        _print_line(HALTED.format(toolchain.upper(), _get_versions()[0]))
        _print_line(
            "The [{}] command [{}] failed in [{}]\n"
            "The pinned toolchain is [{}] version [{}] declared as [{}] in [.env_fab]\n"
            "A dependency that now requires a newer toolchain than the pinned version will fail exactly here, "
            "look above for a line naming a version higher than [{}]\n"
            "The pull was halted at this point, no later module was updated, "
            "nothing was generated and no outdated package report was printed\n"
            "To upgrade, take the latest release from [{}], set [{}] in [.env_fab], "
            "run [fab setup] and re-run [fab pull]\n"
            "The upgrade process is documented under [Upgrading a pinned toolchain] in [CLAUDE.md]".format(
                toolchain, command, working, toolchain, GLOBAL_ENV.get(variable, "unknown"), variable, GLOBAL_ENV.get(variable, "unknown"), releases, variable
            )
        )
        raise


def _run_external(command, working=".", env_overrides=None):
    cwd = ROOT_DIR if working == "." else join(ROOT_MODULE_DIR, working)
    env = os.environ.copy()
    env.update(GLOBAL_ENV)
    env.update(
        {
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "LC_CTYPE": "C.UTF-8",
            "PYTHONIOENCODING": "UTF-8",
        }
    )
    if env_overrides:
        env.update(env_overrides)
    command_args = ["/bin/bash", "-lc", f". {GLOBAL_ENV_PATH} && {command}"]
    process = subprocess.Popen(
        command_args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert process.stdout is not None
    process_stdout = process.stdout
    for chunk in iter(lambda: process_stdout.read(8192), b""):
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    exit_code = process.wait()
    if exit_code != 0:
        raise Exit(f"\nExternal command failed with exit [{exit_code}]\n", code=exit_code)


@functools.lru_cache(maxsize=1)
def _read_version_file():
    return Path(join(dirname(abspath(__file__)), ".version")).read_text()


def _get_versions(version_absolute=None):
    if version_absolute is None:
        version_absolute = _read_version_file()
    version_numeric = int(version_absolute.replace(".", "").replace("-SNAPSHOT", "")) * (-1 if "SNAPSHOT" in version_absolute else 1)
    version_compact = int((abs(version_numeric) - 101001000) * (-1 if "SNAPSHOT" in version_absolute else 1))
    return version_absolute, version_numeric, version_compact


def _get_versions_next(versions=None):
    if versions is None:
        versions = _get_versions()
    version_next_numeric = abs(versions[1]) if "SNAPSHOT" in versions[0] else (abs(versions[1]) + 1)
    version_next_absolute = f"{int(version_next_numeric / 10000000) % 10000}.{int(version_next_numeric / 10000) % 10000}.{version_next_numeric % 10000}"
    return _get_versions(version_next_absolute)


def _get_versions_next_release():
    versions_next_release = _get_versions(_get_versions_next()[0])
    Path(join(dirname(abspath(__file__)), ".version")).write_text(versions_next_release[0])
    _read_version_file.cache_clear()
    return versions_next_release


def _get_versions_next_snapshot():
    versions_next_snapshot = _get_versions(_get_versions_next(_get_versions(_get_versions()[0].replace("-SNAPSHOT", "") if "SNAPSHOT" in _get_versions()[0] else _get_versions()[0]))[0] + "-SNAPSHOT")
    Path(join(dirname(abspath(__file__)), ".version")).write_text(versions_next_snapshot[0])
    _read_version_file.cache_clear()
    return versions_next_snapshot


def _print_line(message):
    print(message)
    sys.stdout.flush()


def _print_header(module, stage, host=None):
    label = module
    if host is not None:
        label = module.replace("all" if module.split("/")[0] == "all" else get_host_label(host), "[" + get_host_label(host) + "]")
    _print_line(HEADER.format(stage.upper(), label.lower().replace("/", "-"), _get_versions()[0]))


def _print_footer(module, stage, host=None):
    label = module
    if host is not None:
        label = module.replace("all" if module.split("/")[0] == "all" else get_host_label(host), "[" + get_host_label(host) + "]")
    _print_line(FOOTER.format(stage.upper(), label.lower().replace("/", "-"), _get_versions()[0]))


def _print_failure(module, stage, host=None):
    label = module
    if host is not None:
        label = module.replace("all" if module.split("/")[0] == "all" else get_host_label(host), "[" + get_host_label(host) + "]")
    _print_line(FAILED.format(stage.upper(), label.lower().replace("/", "-"), _get_versions()[0]))


HOME_DIR = "/home/asystem"
INSTALL_DIR = "/var/lib/asystem/install"
ROOT_DIR = dirname(abspath(__file__))
ROOT_MODULE_DIR = join(ROOT_DIR, "src")
SHARED_MODULE_NAME = "_"
MODEL_MODULE = "rue/mlmodels"
PYTHON_SOURCE_KINDS = ("build", "main", "test")

GLOBAL_ENV_PATH = join(dirname(abspath(__file__)), ".env_fab")
GLOBAL_ENV = _get_env(GLOBAL_ENV_PATH)

TOOLCHAINS = {
    "python": ("PYTHON_VERSION", "https://www.python.org/doc/versions"),
    "go": ("GO_VERSION", "https://go.dev/doc/devel/release"),
    "rust": ("RUST_VERSION", "https://doc.rust-lang.org/beta/releases.html"),
}

HOSTS = {line.split("=")[0]: line.split("=")[-1].split(",") for line in Path(join(dirname(abspath(__file__)), ".hosts")).read_text().strip().split("\n")}

GO_OUTDATED_FORMAT = "{{if and .Update (not .Indirect)}}{{.Path}} {{.Version}} {{.Update.Version}}{{end}}"

RUST_OUTDATED_COLUMNS = '"%-32s %-8s %-7s %s\\n"'

RUST_OUTDATED_FORMAT = (
    '($1 == "Unchanged" || $1 == "Updating") && $3 ~ /^v[0-9]/ && $5 ~ /^v[0-9]/ { '
    "if (!listed++) printf " + RUST_OUTDATED_COLUMNS + ', "Package", "Version", "Latest", "Type"; '
    'held = $3; sub(/^v/, "", held); '
    'available = $5; sub(/^v/, "", available); sub(/\\)$/, "", available); '
    "printf " + RUST_OUTDATED_COLUMNS + ", $2, held, available, "
    '($1 == "Unchanged" ? "latent" : "pending") }'
)

HEADER = "------------------------------------------------------------\n{} STARTING: {}-{}\n------------------------------------------------------------"
FOOTER = "------------------------------------------------------------\n\033[32m{} SUCCESSFUL: {}-{}\033[00m\n------------------------------------------------------------"
HALTED = "------------------------------------------------------------\n\033[31mPULL HALTED BY {} TOOLCHAIN: asystem-{}\033[00m\n------------------------------------------------------------"
FAILED = "------------------------------------------------------------\n\033[31m{} FAILED: {}-{}\033[00m\n------------------------------------------------------------"


class RetainNotDefinedDictResolver(DictResolver):
    def resolve(self, key: str) -> Any | None:
        return self.dict.get(key, f"${key}")
