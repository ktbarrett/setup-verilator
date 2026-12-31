"""Build an installation for the action's runner, without portable-package ABI constraints."""

import os
import shutil
import subprocess
import sys

from .config import BRANCH_VERSIONS, version
from .upstream import source_version


def run(command, **kwargs):
    print("+", " ".join(map(str, command)), flush=True)
    subprocess.run(list(map(str, command)), check=True, **kwargs)


def has_library_headers(env: dict[str, str]) -> bool:
    """Check for the headers that Verilator models with FST trace support include."""
    result = subprocess.run(
        ["g++", "-E", "-x", "c++", "-"],
        input="#include <lz4.h>\n#include <zlib.h>\n",
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.returncode == 0


def library_search_paths(platform: str) -> dict[str, str]:
    """Return the variables that let the compiler find the installed runtime libraries."""
    if not platform.startswith("macos-"):
        return {}
    # Apple Clang does not search the Homebrew prefix. Add only the lz4 prefix, so
    # that no other Homebrew package gets onto the search paths.
    prefix = subprocess.check_output(["brew", "--prefix", "lz4"], text=True).strip()
    paths = {"CPATH": f"{prefix}/include", "LIBRARY_PATH": f"{prefix}/lib"}
    # An empty entry means the current directory, so do not join an empty value.
    return {
        name: f"{os.environ[name]}:{path}" if os.environ.get(name) else path
        for name, path in paths.items()
    }


def dependencies(platform, build, install):
    """Prepare runtime/build tools and return the environment for native commands."""
    env = os.environ.copy()
    for name in ("VERILATOR_ROOT", "VERILATOR_BIN", "VERILATOR_TEST_FLAGS", "INSTALL_TOKEN"):
        env.pop(name, None)
    macos = platform.startswith("macos-")
    if install and macos:
        formulae = ["lz4"]
        if build:
            formulae += ["autoconf", "bison", "flex", "help2man"]
        run(["brew", "install", *formulae], env=env)
    if macos and shutil.which("brew"):
        # Apple's bison is too old for current Verilator; these formulae are keg-only.
        for formula in ("bison", "flex"):
            prefix = subprocess.run(
                ["brew", "--prefix", formula], capture_output=True, text=True, check=False
            )
            if prefix.returncode == 0:
                env["PATH"] = prefix.stdout.strip() + "/bin:" + env["PATH"]
    required = ["make", "perl", "clang++" if macos else "g++"]
    if build:
        required += ["autoconf", "bison", "flex", "help2man"]
    missing = [name for name in required if not shutil.which(name, path=env["PATH"])]
    if install and not macos and (build or missing or not has_library_headers(env)):
        if not shutil.which("apt-get"):
            raise ValueError(
                "Automatic dependency installation requires apt-get; install the packages "
                "yourself and set install-dependencies: 'false'"
            )
        sudo = [] if os.geteuid() == 0 else ["sudo", "-n"]
        run([*sudo, "apt-get", "update"], env=env)
        packages = ["g++", "make", "perl", "liblz4-dev", "zlib1g-dev"]
        if build:
            packages += ["autoconf", "bison", "flex", "help2man", "libfl-dev"]
        run([*sudo, "apt-get", "install", "-y", "--no-install-recommends", *packages], env=env)
        missing = [name for name in required if not shutil.which(name, path=env["PATH"])]
    if missing:
        raise ValueError("Missing required tools: " + ", ".join(missing))
    return env


def build_native(source, prefix, requested, sha, jobs, env):
    """Install at its final prefix; upstream handles the native installation layout."""
    if any(c.isspace() for path in (source, prefix) for c in str(path)):
        raise ValueError("Verilator source and installation paths cannot contain whitespace")
    actual = source_version((source / "configure.ac").read_text())
    if requested not in BRANCH_VERSIONS and actual != requested:
        raise ValueError(f"Requested {requested}, but upstream source declares {actual}")
    env = {**env, "VERILATOR_SRC_VERSION": f"{actual} ({sha})", "CCACHE_DISABLE": "1"}
    if (
        sys.platform == "darwin"
        and version(actual) < (5, 54)
        and shutil.which("brew", path=env["PATH"])
    ):
        flex = subprocess.run(
            ["brew", "--prefix", "flex"], env=env, capture_output=True, text=True, check=False
        )
        if flex.returncode == 0:
            # Older configure scripts can mix Homebrew flex with Apple SDK headers.
            flex_prefix = flex.stdout.strip()
            env["LEX"] = f"{flex_prefix}/bin/flex"
            env["CPPFLAGS"] = f"{env.get('CPPFLAGS', '')} -I{flex_prefix}/include".strip()
    run(["autoconf"], cwd=source, env=env)
    run(
        [
            "sh",
            "./configure",
            f"--prefix={prefix}",
            "--disable-defenv",
            "--disable-tcmalloc",
            "--disable-partial-static",
        ],
        cwd=source,
        env=env,
    )
    run(["make", f"-j{jobs}"], cwd=source, env=env)
    run(["make", "install"], cwd=source, env=env)
    return actual
