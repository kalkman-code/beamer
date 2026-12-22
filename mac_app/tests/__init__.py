"""Install the TCC and Automation guards before importing any Mac test or fixture."""

from . import tcc_guard  # noqa: F401
from . import automation_guard  # noqa: F401
