"""Validate and load the external Qt geometry collector module."""

import importlib.util
import os
from pathlib import Path

ENV_NAME = 'BEAMER_QT_GEOMETRY_COLLECTOR'


def validate_absolute_path(raw_path, *, env_name=ENV_NAME, path_cls=Path):
    """Refuse empty, null-containing, or relative collector paths."""
    if isinstance(raw_path, os.PathLike):
        raw_text = os.fspath(raw_path)
    elif isinstance(raw_path, str):
        raw_text = raw_path
    else:
        raise TypeError(f'{env_name} must be a path string, got {type(raw_path).__name__}')
    if not raw_text or not raw_text.strip():
        raise ValueError(f'{env_name} must be a non-empty absolute path')
    if '\x00' in raw_text:
        raise ValueError(f'{env_name} must not contain null bytes')
    candidate = path_cls(raw_text)
    if not candidate.is_absolute():
        raise ValueError(f'{env_name} must be an absolute path, got {raw_text!r}')
    return candidate


def resolve_collector_path(raw_path, *, env_name=ENV_NAME):
    """Refuse relative paths and resolve an absolute collector path to an existing file."""
    candidate = validate_absolute_path(raw_path, env_name=env_name, path_cls=Path)
    resolved = candidate.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f'{env_name} must point to a file: {resolved}')
    return resolved


def load_collector(module_name, raw_path, *, env_name=ENV_NAME):
    """Validate an absolute collector path and execute it as a Python module."""
    resolved = resolve_collector_path(raw_path, env_name=env_name)
    spec = importlib.util.spec_from_file_location(module_name, resolved)
    if spec is None or spec.loader is None:
        raise ValueError(f'{env_name} could not be loaded as a Python module: {resolved}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
