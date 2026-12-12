from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from services.core.database.store import default_data_dir


def settings_path() -> Path:
    return default_data_dir() / "config" / "settings.json"


def load_or_create_token() -> str:
    configured = os.environ.get("AMH_API_TOKEN")
    if configured:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
        if data.get("api_token") != configured:
            data["api_token"] = configured
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(path.parent, 0o700)
            os.chmod(path, 0o600)
        except OSError:
            pass
        return configured
    path = settings_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            token = data.get("api_token")
            if token:
                return token
        except json.JSONDecodeError:
            pass
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data["api_token"] = token
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token

def load_or_create_instance_id() -> str:
    path = settings_path()
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    instance_id = data.get("instance_id")
    if instance_id:
        return str(instance_id)
    instance_id = secrets.token_hex(8)
    data["instance_id"] = instance_id
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return instance_id

