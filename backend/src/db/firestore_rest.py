"""Pure-HTTP Firestore v1 REST adapter for environments where gRPC/cygrpc DLLs are blocked.

Talks directly to the real Firebase Firestore Emulator (or Cloud Firestore REST API)
using httpx — never an in-memory or SQLite fallback. Supports collections, documents,
structured queries, atomic preconditions, and optimistic-concurrency transactions.
"""
from __future__ import annotations

import functools
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from google.api_core.exceptions import AlreadyExists, Conflict


def _encode_value(val: Any) -> Dict[str, Any]:
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val}
    if isinstance(val, list):
        return {"arrayValue": {"values": [_encode_value(v) for v in val]}}
    if isinstance(val, dict):
        return {
            "mapValue": {
                "fields": {str(k): _encode_value(v) for k, v in val.items()}
            }
        }
    return {"stringValue": str(val)}


def _encode_fields(data: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k): _encode_value(v) for k, v in data.items()}


def _decode_value(v: Dict[str, Any]) -> Any:
    if "nullValue" in v:
        return None
    if "booleanValue" in v:
        return bool(v["booleanValue"])
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "stringValue" in v:
        return str(v["stringValue"])
    if "timestampValue" in v:
        return str(v["timestampValue"])
    if "arrayValue" in v:
        return [_decode_value(item) for item in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return _decode_fields(v["mapValue"].get("fields", {}))
    return None


def _decode_fields(fields: Dict[str, Any]) -> Dict[str, Any]:
    return {k: _decode_value(v) for k, v in (fields or {}).items()}


class RestDocumentSnapshot:
    """Snapshot matching google.cloud.firestore.DocumentSnapshot."""

    def __init__(
        self,
        doc_id: str,
        data: Optional[Dict[str, Any]],
        exists: bool,
        update_time: Optional[str] = None,
    ) -> None:
        self.id = doc_id
        self._data = dict(data) if data is not None else None
        self.exists = exists
        self.update_time = update_time

    def to_dict(self) -> Optional[Dict[str, Any]]:
        return dict(self._data) if self._data is not None else None


class RestTransaction:
    """Optimistic-concurrency transaction backed by Firestore v1 :commit preconditions."""

    def __init__(self, db: "RestFirestoreDb") -> None:
        self._db = db
        self._read_preconditions: Dict[str, Dict[str, Any]] = {}
        self._writes: List[Dict[str, Any]] = []

    def _record_read(self, doc_name: str, snap: RestDocumentSnapshot) -> None:
        if doc_name not in self._read_preconditions:
            if snap.exists and snap.update_time:
                self._read_preconditions[doc_name] = {"updateTime": snap.update_time}
            elif snap.exists:
                self._read_preconditions[doc_name] = {"exists": True}
            else:
                self._read_preconditions[doc_name] = {"exists": False}

    def set(self, ref: "RestDocumentReference", data: Dict[str, Any], merge: bool = False) -> None:
        write: Dict[str, Any] = {
            "update": {
                "name": ref._full_name,
                "fields": _encode_fields(data),
            }
        }
        if merge and data:
            write["updateMask"] = {"fieldPaths": list(data.keys())}
        precond = self._read_preconditions.get(ref._full_name)
        if precond:
            write["currentDocument"] = precond
        self._writes.append(write)

    def create(self, ref: "RestDocumentReference", data: Dict[str, Any]) -> None:
        self._writes.append({
            "update": {
                "name": ref._full_name,
                "fields": _encode_fields(data),
            },
            "currentDocument": {"exists": False},
        })

    def delete(self, ref: "RestDocumentReference") -> None:
        write: Dict[str, Any] = {"delete": ref._full_name}
        precond = self._read_preconditions.get(ref._full_name)
        if precond:
            write["currentDocument"] = precond
        self._writes.append(write)

    def commit(self) -> None:
        if not self._writes:
            return
        url = f"{self._db._base_url}/documents:commit"
        resp = self._db._client.post(url, json={"writes": self._writes}, headers=self._db._headers())
        if resp.status_code == 409 or (resp.status_code == 400 and "FAILED_PRECONDITION" in resp.text):
            raise Conflict(f"Firestore transaction conflict: {resp.text}")
        if resp.status_code >= 400:
            raise RuntimeError(f"Firestore commit failed ({resp.status_code}): {resp.text}")


def rest_transactional(func: Callable) -> Callable:
    """Retry transaction function on optimistic-concurrency Conflict."""
    @functools.wraps(func)
    def wrapper(transaction: RestTransaction, *args, **kwargs):
        last_exc: Optional[Exception] = None
        for attempt in range(5):
            transaction._read_preconditions.clear()
            transaction._writes.clear()
            try:
                result = func(transaction, *args, **kwargs)
                transaction.commit()
                return result
            except Conflict as exc:
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
        raise last_exc  # type: ignore[misc]
    return wrapper


class RestDocumentReference:
    """Reference to a Firestore document over REST."""

    def __init__(self, db: "RestFirestoreDb", collection_path: str, doc_id: str) -> None:
        self._db = db
        self._collection_path = collection_path
        self.id = doc_id
        self.path = f"{collection_path}/{doc_id}"
        self._full_name = f"projects/{db.project_id}/databases/(default)/documents/{self.path}"

    def get(self, transaction: Optional[RestTransaction] = None, timeout: float = 10.0) -> RestDocumentSnapshot:
        url = f"{self._db._documents_url}/{self.path}"
        resp = self._db._client.get(url, headers=self._db._headers(), timeout=timeout)
        if resp.status_code == 404:
            snap = RestDocumentSnapshot(self.id, None, exists=False)
        elif resp.status_code >= 400:
            raise RuntimeError(f"Firestore get failed ({resp.status_code}): {resp.text}")
        else:
            payload = resp.json()
            snap = RestDocumentSnapshot(
                doc_id=self.id,
                data=_decode_fields(payload.get("fields", {})),
                exists=True,
                update_time=payload.get("updateTime"),
            )
        if transaction is not None:
            transaction._record_read(self._full_name, snap)
        return snap

    def set(self, data: Dict[str, Any], merge: bool = False) -> None:
        url = f"{self._db._documents_url}/{self.path}"
        params: List[Tuple[str, str]] = []
        if merge and data:
            for k in data.keys():
                params.append(("updateMask.fieldPaths", str(k)))
        resp = self._db._client.patch(
            url,
            params=params,
            json={"fields": _encode_fields(data)},
            headers=self._db._headers(),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Firestore set failed ({resp.status_code}): {resp.text}")

    def create(self, data: Dict[str, Any]) -> None:
        url = f"{self._db._documents_url}/{self.path}"
        params = [("currentDocument.exists", "false")]
        resp = self._db._client.patch(
            url,
            params=params,
            json={"fields": _encode_fields(data)},
            headers=self._db._headers(),
        )
        if resp.status_code == 409 or "ALREADY_EXISTS" in resp.text:
            raise AlreadyExists(f"Document {self.path} already exists")
        if resp.status_code >= 400:
            raise RuntimeError(f"Firestore create failed ({resp.status_code}): {resp.text}")

    def delete(self) -> None:
        url = f"{self._db._documents_url}/{self.path}"
        resp = self._db._client.delete(url, headers=self._db._headers())
        if resp.status_code not in (200, 204, 404):
            raise RuntimeError(f"Firestore delete failed ({resp.status_code}): {resp.text}")


_OP_MAP = {
    "==": "EQUAL",
    "!=": "NOT_EQUAL",
    "<": "LESS_THAN",
    "<=": "LESS_THAN_OR_EQUAL",
    ">": "GREATER_THAN",
    ">=": "GREATER_THAN_OR_EQUAL",
    "in": "IN",
    "array_contains": "ARRAY_CONTAINS",
}


class RestQuery:
    """Structured query builder for RestCollectionReference."""

    def __init__(
        self,
        db: "RestFirestoreDb",
        collection_id: str,
        filters: Optional[List[Tuple[str, str, Any]]] = None,
        order_bys: Optional[List[Tuple[str, str]]] = None,
        limit_val: Optional[int] = None,
    ) -> None:
        self._db = db
        self._collection_id = collection_id
        self._filters = list(filters or [])
        self._order_bys = list(order_bys or [])
        self._limit = limit_val

    def where(self, field_path: Any = None, op_string: Optional[str] = None, value: Any = None, filter: Any = None) -> "RestQuery":
        if filter is not None:
            f_field = getattr(filter, "field_path", None)
            f_op = getattr(filter, "op_string", None)
            f_val = getattr(filter, "value", None)
        else:
            f_field, f_op, f_val = field_path, op_string, value
        return RestQuery(
            self._db,
            self._collection_id,
            filters=self._filters + [(str(f_field), str(f_op), f_val)],
            order_bys=self._order_bys,
            limit_val=self._limit,
        )

    def order_by(self, field_path: str, direction: str = "ASCENDING") -> "RestQuery":
        dir_norm = "DESCENDING" if str(direction).upper().startswith("DESC") else "ASCENDING"
        return RestQuery(
            self._db,
            self._collection_id,
            filters=self._filters,
            order_bys=self._order_bys + [(field_path, dir_norm)],
            limit_val=self._limit,
        )

    def limit(self, count: int) -> "RestQuery":
        return RestQuery(
            self._db,
            self._collection_id,
            filters=self._filters,
            order_bys=self._order_bys,
            limit_val=int(count),
        )

    def get(self, timeout: float = 10.0) -> List[RestDocumentSnapshot]:
        structured: Dict[str, Any] = {
            "from": [{"collectionId": self._collection_id}],
        }
        if len(self._filters) == 1:
            f_field, f_op, f_val = self._filters[0]
            structured["where"] = {
                "fieldFilter": {
                    "field": {"fieldPath": f_field},
                    "op": _OP_MAP.get(f_op, "EQUAL"),
                    "value": _encode_value(f_val),
                }
            }
        elif len(self._filters) > 1:
            structured["where"] = {
                "compositeFilter": {
                    "op": "AND",
                    "filters": [
                        {
                            "fieldFilter": {
                                "field": {"fieldPath": f_field},
                                "op": _OP_MAP.get(f_op, "EQUAL"),
                                "value": _encode_value(f_val),
                            }
                        }
                        for f_field, f_op, f_val in self._filters
                    ],
                }
            }
        if self._order_bys:
            structured["orderBy"] = [
                {"field": {"fieldPath": fp}, "direction": dr}
                for fp, dr in self._order_bys
            ]
        if self._limit is not None:
            structured["limit"] = self._limit

        url = f"{self._db._documents_url}:runQuery"
        resp = self._db._client.post(
            url,
            json={"structuredQuery": structured},
            headers=self._db._headers(),
            timeout=timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Firestore runQuery failed ({resp.status_code}): {resp.text}")
        rows = resp.json()
        snaps: List[RestDocumentSnapshot] = []
        for item in rows:
            doc = item.get("document")
            if not doc:
                continue
            doc_name = doc.get("name", "")
            doc_id = doc_name.rsplit("/", 1)[-1]
            snaps.append(
                RestDocumentSnapshot(
                    doc_id=doc_id,
                    data=_decode_fields(doc.get("fields", {})),
                    exists=True,
                    update_time=doc.get("updateTime"),
                )
            )
        return snaps

    def stream(self, timeout: float = 10.0) -> List[RestDocumentSnapshot]:
        return self.get(timeout=timeout)


class RestCollectionReference(RestQuery):
    """Collection reference supporting .document(), .where(), .limit(), .get(), .stream()."""

    def __init__(self, db: "RestFirestoreDb", collection_id: str) -> None:
        super().__init__(db, collection_id)

    def document(self, doc_id: str) -> RestDocumentReference:
        return RestDocumentReference(self._db, self._collection_id, doc_id)


class RestFirestoreDb:
    """Firestore client backed by official Firestore v1 REST API."""

    def __init__(self, project_id: str, host: Optional[str] = None) -> None:
        self.project_id = project_id
        emu_host = host or os.environ.get("FIRESTORE_EMULATOR_HOST")
        if emu_host:
            if not emu_host.startswith("http"):
                emu_host = f"http://{emu_host}"
            self._origin = emu_host.rstrip("/")
            self._is_emulator = True
        else:
            self._origin = "https://firestore.googleapis.com"
            self._is_emulator = False
        self._base_url = f"{self._origin}/v1/projects/{project_id}/databases/(default)"
        self._documents_url = f"{self._base_url}/documents"
        self._client = httpx.Client(timeout=10.0)

    def _headers(self) -> Dict[str, str]:
        if self._is_emulator:
            # Emulator recognizes "Authorization: Bearer owner" for admin access bypassing rules
            return {"Authorization": "Bearer owner", "Content-Type": "application/json"}
        # Production ADC token
        import google.auth
        from google.auth.transport.requests import Request
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/datastore"])
        if not creds.valid:
            creds.refresh(Request())
        return {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}

    def collection(self, name: str) -> RestCollectionReference:
        return RestCollectionReference(self, name)

    def transaction(self) -> RestTransaction:
        return RestTransaction(self)
