"""Architecture identifiers shared by component and native package tools."""
from typing import NamedTuple


class Architecture(NamedTuple):
    name: str
    machine: str
    elf_machine: int

    @property
    def musl_loader(self):
        return f'ld-musl-{self.machine}.so.1'

    @property
    def musl_libc(self):
        return f'libc.musl-{self.machine}.so.1'

    @property
    def manylinux_platform(self):
        return f'manylinux2014_{self.machine}'

    @property
    def linux_target(self):
        return f'linux/{self.name}'

    def matches_elf(self, header):
        # Both supported platforms use little-endian ELF64.
        return (len(header) >= 20 and header[:6] == b'\x7fELF\x02\x01'
                and int.from_bytes(header[18:20], 'little') == self.elf_machine)


ARCHITECTURES = {
    'amd64': Architecture('amd64', 'x86_64', 62),
    'arm64': Architecture('arm64', 'aarch64', 183),
}


def descriptor(name='amd64'):
    try:
        return ARCHITECTURES[name]
    except KeyError:
        raise ValueError(f'Unsupported architecture: {name}') from None
