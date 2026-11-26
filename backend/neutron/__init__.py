"""Neutron: self-hosted mail with smart search, views and routing."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("neutron-mail")
except PackageNotFoundError:  # running from a source tree without installing
    __version__ = "0.0.0+unknown"
