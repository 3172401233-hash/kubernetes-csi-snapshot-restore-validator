# -*- coding: utf-8 -*-
"""Load :class:`RestoreInput` from JSON fixtures / dict data.

This is an offline loader only: it reads local files or in-memory dicts and
never contacts the Kubernetes API.
"""

from __future__ import annotations

import json
from dataclasses import fields
from typing import Any, Dict, Set, Type

from .models import (
    MountEvent,
    PersistentVolume,
    PersistentVolumeClaim,
    Pod,
    RestoreInput,
    RestoreProgress,
    VolumeSnapshot,
    VolumeSnapshotContent,
)
from .quantity import parse_quantity


def _build(cls: Type[Any], data: Dict[str, Any], quantity_fields: Set[str]) -> Any:
    kwargs: Dict[str, Any] = {}
    valid = {field.name for field in fields(cls)}
    for key, value in data.items():
        if key not in valid:
            # Forward-compatible: ignore unknown Kubernetes-style fields.
            continue
        if key in quantity_fields and value is not None:
            kwargs[key] = parse_quantity(value)
        else:
            kwargs[key] = value
    return cls(**kwargs)


def load_input(data: Dict[str, Any]) -> RestoreInput:
    """Build a :class:`RestoreInput` from a plain JSON-like mapping."""
    if not isinstance(data, dict):
        raise ValueError("input must be a JSON object")

    snapshots = [
        _build(VolumeSnapshot, item, {"restore_size"})
        for item in data.get("volume_snapshots", []) or []
    ]
    contents = [
        _build(VolumeSnapshotContent, item, {"restore_size"})
        for item in data.get("snapshot_contents", []) or []
    ]
    pvcs = [
        _build(PersistentVolumeClaim, item, {"requested", "actual_capacity"})
        for item in data.get("pvcs", []) or []
    ]
    pvs = [
        _build(PersistentVolume, item, {"capacity"})
        for item in data.get("pvs", []) or []
    ]
    pods = [_build(Pod, item, set()) for item in data.get("pods", []) or []]
    events = [
        _build(MountEvent, item, {"mounted_capacity"})
        for item in data.get("mount_events", []) or []
    ]
    progress = (
        _build(RestoreProgress, data["progress"], set())
        if data.get("progress")
        else None
    )

    return RestoreInput(
        volume_snapshots=snapshots,
        snapshot_contents=contents,
        pvcs=pvcs,
        pvs=pvs,
        pods=pods,
        mount_events=events,
        progress=progress,
        target_namespace=data.get("target_namespace"),
        target_pvc_name=data.get("target_pvc_name"),
        source_label=data.get("source_label"),
    )


def load_input_file(path: str) -> RestoreInput:
    """Load a JSON fixture from a local path (no network / cluster access)."""
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return load_input(data)
