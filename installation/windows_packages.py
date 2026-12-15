"""Select the same Native and Engine packages for the installed client and IIS."""
import functools
from pathlib import Path
import subprocess


@functools.lru_cache(maxsize=None)
def component_package(name, source, *settings):
    """A Laplace repository's installed CMake package prefix (package.ps1: built once per revision and settings)."""
    script = Path(__file__).resolve().parent.parent / 'package.ps1'
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(script), name, str(source), *settings],
                            stdout=subprocess.PIPE, text=True)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if result.returncode or not lines:
        raise RuntimeError('package.ps1 ' + name + ' failed: ' + result.stdout)
    return Path(lines[-1].strip())


def native_package(config):
    """The LaplaceNative package directory for the declared Native source."""
    return component_package('laplace-native', str(config['native']), 'LAPLACE_NATIVE_TESTS=OFF') / 'lib/cmake/LaplaceNative'


def engine_package(config):
    """The LaplaceEngine package prefix for the declared Engine source, built against the declared Native's package."""
    return component_package('laplace-engine', str(config['engine']), 'LaplaceNative_DIR=' + native_package(config).as_posix(),
                             'LAPLACE_INSTALL_RECIPE_RESOURCES=OFF', 'LAPLACE_CONNINFO=')
