"""Find an effect in a client's shaders.pkg under the name that client gives it."""

import re
from zipfile import ZipFile

_DX_VARIANT = re.compile(r"\.(10|11)\.dx11\.fxo$")


def read_fxo(package: ZipFile, member: str) -> tuple[str, bytes]:
    """(name, contents) of an effect named as in 2.4.2.2; 2.4.3 has one `.1` file in place of the .10/.11 pair.

    Only the name is resolved: the stage order and bytecode behind a `.1` name differ from 2.4.2.2.
    """
    names = set(package.namelist())
    for name in dict.fromkeys((member, _DX_VARIANT.sub(".1.dx11.fxo", member))):
        if name in names:
            return name, package.read(name)
    raise KeyError(f"{member} is not in {package.filename}, nor is its .1 form")
