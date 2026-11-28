"""Persistencia mínima: a qué dispositivo pertenece cada sesión y qué modelo tiene elegido, más los
ajustes de la página de administración (modelos preferidos y ocultos, modelos que fallan) y las
métricas de consumo de cada turno (`metrics.py`: solo tamaños y contadores).

Sobrevive a reinicios del gateway, para que el móvil reconecte a la misma sesión de Hermes.
No guarda mensajes ni credenciales.
"""

# Filas de `turn_metrics` que se conservan (las más antiguas se borran).
METRICS_KEEP = 20_000

import json
import sqlite3
import threading
import time


class SessionRegistry:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS sessions ("
                "id TEXT PRIMARY KEY, device_id TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            columns = {row[1] for row in self._db.execute("PRAGMA table_info(sessions)")}
            if "model" not in columns:  # tablas creadas antes de poder elegir modelo
                self._db.execute("ALTER TABLE sessions ADD COLUMN model TEXT")
            # Compactación desde la app (doc 39 §8): la sesión del móvil pasa a otra de Hermes
            # (`hermes_id`; vacío = la misma) y el resumen (`carry`) se antepone al siguiente mensaje.
            if "hermes_id" not in columns:
                self._db.execute("ALTER TABLE sessions ADD COLUMN hermes_id TEXT")
            if "carry" not in columns:
                self._db.execute("ALTER TABLE sessions ADD COLUMN carry TEXT")
            # Agente elegido (doc 39 §2.1): profile de Hermes; vacío = el principal.
            if "agent" not in columns:
                self._db.execute("ALTER TABLE sessions ADD COLUMN agent TEXT")
            # Ficheros entre móvil y agente (doc 39 §11): `direction` = `up` (del móvil) o `down` (del agente).
            # `path` es la ruta en el Gateway; nunca se manda al móvil.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS files ("
                "id TEXT PRIMARY KEY, session_id TEXT NOT NULL, device_id TEXT NOT NULL, direction TEXT NOT NULL, "
                "name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, path TEXT NOT NULL, ts REAL NOT NULL)"
            )
            self._db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # Tokens de dispositivo creados desde `/admin`: solo el hash SHA-256 del token.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS devices ("
                "token_hash TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            # Móviles emparejados (2026-10-01): `public_key` (SPKI en base64) y `token_hash` = SHA-256 de la clave.
            device_cols = {r[1] for r in self._db.execute("PRAGMA table_info(devices)")}
            if "public_key" not in device_cols:
                self._db.execute("ALTER TABLE devices ADD COLUMN public_key TEXT")
            # Métricas por turno: columnas de filtrado + la fila completa en JSON (`metrics.TurnRecord.row`).
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS turn_metrics ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, session_id TEXT NOT NULL, "
                "model TEXT, data TEXT NOT NULL)"
            )
            self._db.execute("CREATE INDEX IF NOT EXISTS turn_metrics_ts ON turn_metrics (ts)")
            # Cambios de los ajustes de /admin (`runtime_config.py`): para saber qué se tocó y deshacerlo.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS config_changes ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, key TEXT NOT NULL, old TEXT, new TEXT)"
            )
            # Dispositivos con los avisos activados (doc 39 §9). `endpoint`/`p256dh`/`auth` son del canal antiguo por
            # ntfy; con el canal del Gateway (2026-10-01) valen `gateway` y vacíos.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS push_subscriptions ("
                "device_id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL, "
                "updated_at REAL NOT NULL)"
            )
            # Avisos pendientes por dispositivo (push.py): se guardan 24 h para la app que reconecta.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS notifications ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, ts REAL NOT NULL, payload TEXT NOT NULL)"
            )
            self._db.execute("CREATE INDEX IF NOT EXISTS notifications_device ON notifications (device_id, id)")
            # Vigilancia (security.py): sucesos de seguridad y redes desde las que entra cada dispositivo.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS security_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, ip TEXT, "
                "device_id TEXT, detail TEXT)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS device_networks ("
                "device_id TEXT NOT NULL, network TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL, "
                "last_ip TEXT, PRIMARY KEY (device_id, network))"
            )
            self._db.commit()

    # ─── Avisos ─────────────────────────────────────────────────────────

    def push_devices(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT device_id FROM push_subscriptions")]

    def enable_push(self, device_id: str) -> None:
        self.set_push_subscription(device_id, "gateway", "", "")

    def add_notification(self, device_id: str, payload: dict, ts: float, cutoff: float, per_device: int) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO notifications (device_id, ts, payload) VALUES (?, ?, ?)",
                (device_id, ts, json.dumps(payload, ensure_ascii=False)),
            )
            self._db.execute("DELETE FROM notifications WHERE ts < ?", (cutoff,))
            self._db.execute(
                "DELETE FROM notifications WHERE device_id = ? AND id NOT IN "
                "(SELECT id FROM notifications WHERE device_id = ? ORDER BY id DESC LIMIT ?)",
                (device_id, device_id, per_device),
            )
            self._db.commit()
            return cur.lastrowid

    def notifications(self, device_id: str, since: int, cutoff: float) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, payload FROM notifications WHERE device_id = ? AND id > ? AND ts >= ? ORDER BY id",
                (device_id, since, cutoff),
            ).fetchall()
        return [{**json.loads(p), "id": i} for i, p in rows]

    def delete_notifications(self, device_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM notifications WHERE device_id = ?", (device_id,))
            self._db.commit()

    # ─── Vigilancia ─────────────────────────────────────────────────────

    def add_security_event(self, ts: float, kind: str, ip: str | None, device_id: str | None, detail: str | None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO security_events (ts, kind, ip, device_id, detail) VALUES (?, ?, ?, ?, ?)",
                (ts, kind, ip, device_id, detail),
            )
            self._db.execute("DELETE FROM security_events WHERE id <= (SELECT MAX(id) FROM security_events) - 5000")
            self._db.commit()

    def security_events(self, limit: int = 200, kind: str | None = None) -> list[dict]:
        query = "SELECT ts, kind, ip, device_id, detail FROM security_events"
        params: tuple = ()
        if kind:
            query += " WHERE kind = ?"
            params = (kind,)
        with self._lock:
            rows = self._db.execute(query + " ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
        return [{"ts": ts, "kind": k, "ip": ip, "device_id": d, "detail": det} for ts, k, ip, d, det in rows]

    def device_networks(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT device_id, network, first_seen, last_seen, last_ip FROM device_networks ORDER BY last_seen DESC"
            ).fetchall()
        return [{"device_id": d, "network": n, "first_seen": f, "last_seen": l, "last_ip": ip} for d, n, f, l, ip in rows]

    def touch_device_network(self, device_id: str, network: str, ip: str, ts: float) -> bool:
        """Anota que [device_id] entró desde [network]. `True` si es una red nueva y no la primera del dispositivo."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE device_networks SET last_seen = ?, last_ip = ? WHERE device_id = ? AND network = ?",
                (ts, ip, device_id, network),
            )
            new = cur.rowcount == 0
            if new:
                known = self._db.execute(
                    "SELECT COUNT(*) FROM device_networks WHERE device_id = ?", (device_id,)
                ).fetchone()[0]
                self._db.execute(
                    "INSERT INTO device_networks (device_id, network, first_seen, last_seen, last_ip) VALUES (?, ?, ?, ?, ?)",
                    (device_id, network, ts, ts, ip),
                )
                new = known > 0  # la primera red del dispositivo es su punto de partida, no una novedad
            self._db.commit()
        return new

    def forget_device_networks(self, device_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM device_networks WHERE device_id = ?", (device_id,))
            self._db.commit()

    def setting(self, key: str, default=None):
        """Ajuste guardado como JSON; [default] si no existe o está dañado."""
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value))
            )
            self._db.commit()

    def add_device(self, token_hash: str, name: str, public_key: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO devices (token_hash, name, created_at, public_key) VALUES (?, ?, ?, ?)",
                (token_hash, name, time.time(), public_key),
            )
            self._db.commit()

    def devices(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT token_hash, name, created_at, public_key FROM devices ORDER BY created_at"
            ).fetchall()
        return [{"token_hash": h, "name": n, "created_at": c, "public_key": k} for h, n, c, k in rows]

    def device_hashes(self) -> set[str]:
        """Hashes de los tokens fijos (sin los móviles emparejados, que no tienen token)."""
        with self._lock:
            return {row[0] for row in self._db.execute("SELECT token_hash FROM devices WHERE public_key IS NULL")}

    def device_keys(self) -> dict[str, str]:
        """`{hash de la clave: clave pública}` de los móviles emparejados."""
        with self._lock:
            rows = self._db.execute("SELECT token_hash, public_key FROM devices WHERE public_key IS NOT NULL").fetchall()
        return {h: k for h, k in rows}

    def rename_device(self, token_hash: str, name: str) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE devices SET name = ? WHERE token_hash = ?", (name, token_hash))
            self._db.commit()
        return cur.rowcount > 0

    def delete_device(self, token_hash: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM devices WHERE token_hash = ?", (token_hash,))
            self._db.commit()
        return cur.rowcount > 0

    def sessions_by_device(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute("SELECT device_id, COUNT(*) FROM sessions GROUP BY device_id").fetchall()
        return {d: n for d, n in rows}

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    def add(self, session_id: str, device_id: str, model: str | None = None, agent: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO sessions (id, device_id, created_at, model, agent) VALUES (?, ?, ?, ?, ?)",
                (session_id, device_id, time.time(), model, agent),
            )
            self._db.commit()

    def agent(self, session_id: str) -> str | None:
        """Profile de Hermes de la sesión; `None` = el principal (también las sesiones anteriores a elegirlo)."""
        with self._lock:
            row = self._db.execute("SELECT agent FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row[0] if row and row[0] else None

    # ─── Ficheros (doc 39 §11) ──────────────────────────────────────────

    def add_file(self, file_id: str, session_id: str, device_id: str, direction: str, name: str, mime: str,
                 size: int, path: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO files (id, session_id, device_id, direction, name, mime, size, path, ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (file_id, session_id, device_id, direction, name, mime, size, path, time.time()),
            )
            self._db.commit()

    def file(self, file_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, session_id, device_id, direction, name, mime, size, path, ts FROM files WHERE id = ?",
                (file_id,),
            ).fetchone()
        keys = ("id", "session_id", "device_id", "direction", "name", "mime", "size", "path", "ts")
        return dict(zip(keys, row)) if row else None

    def model(self, session_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT model FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row[0] if row else None

    def set_model(self, session_id: str, model: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET model = ? WHERE id = ?", (model, session_id))
            self._db.commit()

    def hermes_id(self, session_id: str) -> str:
        """Sesión de Hermes que hay detrás de la del móvil (la misma salvo tras compactar)."""
        with self._lock:
            row = self._db.execute("SELECT hermes_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return (row[0] if row else None) or session_id

    def set_hermes_id(self, session_id: str, hermes_id: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET hermes_id = ? WHERE id = ?", (hermes_id, session_id))
            self._db.commit()

    def carry(self, session_id: str) -> str | None:
        """Resumen de la compactación pendiente de enviar con el próximo mensaje."""
        with self._lock:
            row = self._db.execute("SELECT carry FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row[0] if row else None

    def set_carry(self, session_id: str, text: str | None) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET carry = ? WHERE id = ?", (text, session_id))
            self._db.commit()

    def owner(self, session_id: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT device_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return row[0] if row else None

    def set_push_subscription(self, device_id: str, endpoint: str, p256dh: str, auth: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO push_subscriptions (device_id, endpoint, p256dh, auth, updated_at) VALUES (?, ?, ?, ?, ?)",
                (device_id, endpoint, p256dh, auth, time.time()),
            )
            self._db.commit()

    def delete_push_subscription(self, device_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM push_subscriptions WHERE device_id = ?", (device_id,))
            self._db.execute("DELETE FROM notifications WHERE device_id = ?", (device_id,))
            self._db.commit()

    def push_subscriptions(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT device_id, endpoint, p256dh, auth, updated_at FROM push_subscriptions ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(zip(("device_id", "endpoint", "p256dh", "auth", "updated_at"), r)) for r in rows]

    def add_config_change(self, ts: float, key: str, old, new) -> None:
        """`new` = `None` significa «restablecido» (vuelve al valor del .env o del código)."""
        with self._lock:
            self._db.execute(
                "INSERT INTO config_changes (ts, key, old, new) VALUES (?, ?, ?, ?)",
                (ts, key, json.dumps(old, ensure_ascii=False), None if new is None else json.dumps(new, ensure_ascii=False)),
            )
            self._db.execute("DELETE FROM config_changes WHERE id <= (SELECT MAX(id) FROM config_changes) - 1000")
            self._db.commit()

    def config_changes(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, key, old, new FROM config_changes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {"ts": ts, "key": key, "old": json.loads(old) if old is not None else None,
             "new": json.loads(new) if new is not None else None, "reset": new is None}
            for ts, key, old, new in rows
        ]

    def add_turn_metrics(self, row: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO turn_metrics (ts, session_id, model, data) VALUES (?, ?, ?, ?)",
                (row["ts"], row["session_id"], row.get("model"), json.dumps(row, ensure_ascii=False)),
            )
            self._db.execute(
                "DELETE FROM turn_metrics WHERE id <= (SELECT MAX(id) FROM turn_metrics) - ?", (METRICS_KEEP,)
            )
            self._db.commit()

    def turn_metrics(self, since: float = 0.0, session_id: str | None = None, limit: int = 1000) -> list[dict]:
        """Filas desde [since] (las más recientes primero), opcionalmente de una sesión."""
        query, args = "SELECT data FROM turn_metrics WHERE ts >= ?", [since]
        if session_id:
            query += " AND session_id = ?"
            args.append(session_id)
        query += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(query, args).fetchall()
        return [json.loads(r[0]) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()
