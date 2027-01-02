import base64
import copy
import hashlib
import heapq
import json
import math
import re
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from sqlalchemy import (Float, String, and_, case, cast, func, literal, null, or_, type_coerce,
                        not_ as sqlalchemy_not, or_ as sqlalchemy_or)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from . import models, models_action, templating, type_hierarchy
from .geo_bounds import bounds_of


def now_ts() -> int:
    return int(time.time())


def create_audit_log(
    db: Session,
    *,
    actor: str,
    event_type: str,
    subject_type: str,
    subject_id: str,
    payload: Optional[Dict[str, Any]] = None,
) -> models_action.AuditLog:
    log = models_action.AuditLog(
        id=str(uuid.uuid4()),
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload or {},
        created_at=now_ts(),
    )
    db.add(log)
    return log


def _schema_type(definition: Any) -> Optional[str]:
    """The runtime type of a property, however the store spells it.

    Two stores, two spellings. `ObjectType.properties` carries `type`;
    `ObjectTypeProfile.properties` carries `base_type` and deliberately omits
    `type` (`ontology_core._stored_property_spec` sets it only when the spec is
    not profile-backed). Reading `type` alone therefore returned None for every
    profile-backed property, and `_matches_type(value, None)` is True -- so
    routing validation at the live schema, which R3 did, would have quietly
    validated nothing at all for exactly the types that had been edited.
    """
    if isinstance(definition, dict):
        declared = definition.get("type")
        if declared:
            return declared
        base_type = definition.get("base_type")
        if base_type:
            from .ontology_core import _runtime_schema_type

            return _runtime_schema_type(str(base_type))
        return None
    if isinstance(definition, str):
        return definition
    return None


def _schema_active(definition: Any) -> bool:
    """An archived property is a property being retired, not one being enforced."""
    if not isinstance(definition, dict):
        return True
    return str(definition.get("status", "active")).lower() == "active"


def _schema_required(definition: Any) -> bool:
    return bool(isinstance(definition, dict)
                and definition.get("required")
                and _schema_active(definition))


def _constraint_errors(field: str, value: Any, definition: Any) -> List[str]:
    """The declared constraints, applied.

    `ontology_core.ObjectTypePropertyCreate` accepts minimum, maximum,
    min_length, max_length, pattern and enum; `_validate_property_constraints`
    checks they are mutually consistent -- that minimum does not exceed maximum --
    and then nothing ever compared a value against any of them. An
    enum-constrained property accepted any string for as long as the field has
    existed.
    """
    if not isinstance(definition, dict) or not _schema_active(definition):
        return []

    errors: List[str] = []

    enum_values = definition.get("enum") or []
    # `True == 1` in Python, so an enum of several kinds (`[2, true, false]`, read as json)
    # would take 1 and 0 for true and false: a match also needs the same boolean-ness (review 9).
    if enum_values and not any(value == candidate and isinstance(value, bool) == isinstance(candidate, bool)
                               for candidate in enum_values):
        allowed = ", ".join(repr(candidate) for candidate in enum_values[:6])
        if len(enum_values) > 6:
            allowed += ", ..."
        errors.append(f"Property '{field}' must be one of [{allowed}], got {value!r}")

    pattern = definition.get("pattern")
    if pattern and isinstance(value, str):
        from . import pattern_rules

        try:
            if pattern_rules.compile_pattern(pattern, definition.get("pattern_flags")).search(value) is None:
                errors.append(f"Property '{field}' does not match pattern {pattern!r}")
        except (re.error, ValueError):
            # An unusable pattern is a defect in the schema, not in the row, and
            # failing the write would blame the wrong author. `/ontology/validate`
            # is where a bad declaration should surface.
            pass

    # bool is an int in Python, and `True >= minimum` is a comparison nobody
    # declared. Numeric bounds apply to numbers.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = definition.get("minimum")
        maximum = definition.get("maximum")
        if minimum is not None and value < minimum:
            errors.append(f"Property '{field}' is below the minimum of {minimum}")
        if maximum is not None and value > maximum:
            errors.append(f"Property '{field}' is above the maximum of {maximum}")
        exclusive_minimum = definition.get("exclusive_minimum")
        exclusive_maximum = definition.get("exclusive_maximum")
        if exclusive_minimum is not None and value <= exclusive_minimum:
            errors.append(f"Property '{field}' must be greater than {exclusive_minimum}")
        if exclusive_maximum is not None and value >= exclusive_maximum:
            errors.append(f"Property '{field}' must be less than {exclusive_maximum}")

    if isinstance(value, (str, list)):
        min_length = definition.get("min_length")
        max_length = definition.get("max_length")
        if min_length is not None and len(value) < min_length:
            errors.append(f"Property '{field}' is shorter than the minimum length of {min_length}")
        if max_length is not None and len(value) > max_length:
            errors.append(f"Property '{field}' is longer than the maximum length of {max_length}")

    return errors


def _matches_type(value: Any, declared_type: Optional[str]) -> bool:
    if declared_type in (None, "any"):
        return True
    if declared_type == "string":
        return isinstance(value, str)
    if declared_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if declared_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared_type == "boolean":
        return isinstance(value, bool)
    if declared_type == "array":
        return isinstance(value, list)
    if declared_type == "object":
        return isinstance(value, dict)
    if declared_type == "json":
        return isinstance(value, (dict, list, str, int, float, bool)) or value is None
    if declared_type in {"geometry", "geojson"}:
        return validate_geojson_geometry(value)
    return True


def validate_object_properties(object_type: models.ObjectType, properties: Dict[str, Any],
                               schema: Optional[Dict[str, Any]] = None) -> List[str]:
    """Errors in `properties` against the object type's declared schema.

    `schema` exists because `object_type.properties` is not always where the
    declared schema lives. Once an ObjectTypeProfile exists, property edits are
    written to the profile and this column stops being updated, so validating
    from it enforces the schema as it was at creation and ignores every edit
    since. Callers that have resolved the live schema pass it; the four that
    predate this pass nothing and behave exactly as before.
    """
    errors: List[str] = []
    schema = schema if schema is not None else (object_type.properties or {})

    for field, definition in schema.items():
        if _schema_required(definition) and field not in properties:
            errors.append(f"Missing required property '{field}'")

    for field, value in properties.items():
        if field not in schema:
            continue
        definition = schema[field]
        declared_type = _schema_type(definition)
        if not _matches_type(value, declared_type):
            errors.append(f"Property '{field}' expected {declared_type}, got {type(value).__name__}")
            # A value of the wrong type cannot meaningfully be range- or
            # length-checked, and reporting both would bury the cause under its
            # consequence.
            continue
        errors.extend(_constraint_errors(field, value, definition))

    # Rules between two properties of the object (I33), checked once both hold a value.
    from . import property_pairs

    errors.extend(message for _, _, message in property_pairs.object_failures(schema, properties))
    return errors


def validate_action_parameters(action_type: models.ActionType, parameters: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    schema = action_type.parameters or {}

    for field, definition in schema.items():
        required = _schema_required(definition) or not isinstance(definition, dict)
        if required and field not in parameters:
            errors.append(f"Missing required parameter '{field}'")
            continue
        if field not in parameters:
            continue
        declared_type = _schema_type(definition)
        if not _matches_type(parameters[field], declared_type):
            errors.append(f"Parameter '{field}' expected {declared_type}, got {type(parameters[field]).__name__}")

    return errors


EARTH_RADIUS_METERS = 6371008.8
WGS84_A = 6378137.0
WGS84_F = 1 / 298.257223563
UTM_K0 = 0.9996
LATITUDE_BANDS = "CDEFGHJKLMNPQRSTUVWX"
MGRS_EASTING_SETS = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")
MGRS_NORTHING_LETTERS = "ABCDEFGHJKLMNPQRSTUV"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_lon_lat_pair(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return False
    lon, lat = value[0], value[1]
    return _is_number(lon) and _is_number(lat) and -180 <= float(lon) <= 180 and -90 <= float(lat) <= 90


def _iter_positions(coordinates: Any) -> Iterable[Tuple[float, float]]:
    if _is_lon_lat_pair(coordinates):
        yield float(coordinates[0]), float(coordinates[1])
        return
    if isinstance(coordinates, list):
        for item in coordinates:
            yield from _iter_positions(item)


def validate_geojson_geometry(geometry: Any) -> bool:
    if not isinstance(geometry, dict):
        return False

    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if geometry_type == "Point":
        return _is_lon_lat_pair(coordinates)
    if geometry_type == "LineString":
        return isinstance(coordinates, list) and len(coordinates) >= 2 and all(_is_lon_lat_pair(item) for item in coordinates)
    if geometry_type == "Polygon":
        if not isinstance(coordinates, list) or not coordinates:
            return False
        for ring in coordinates:
            if not isinstance(ring, list) or len(ring) < 4 or not all(_is_lon_lat_pair(item) for item in ring):
                return False
            if ring[0][:2] != ring[-1][:2]:
                return False
        return True
    if geometry_type == "MultiPoint":
        return isinstance(coordinates, list) and all(_is_lon_lat_pair(item) for item in coordinates)
    if geometry_type == "MultiLineString":
        return isinstance(coordinates, list) and all(
            isinstance(line, list) and len(line) >= 2 and all(_is_lon_lat_pair(item) for item in line)
            for line in coordinates
        )
    if geometry_type == "MultiPolygon":
        return isinstance(coordinates, list) and all(
            validate_geojson_geometry({"type": "Polygon", "coordinates": polygon})
            for polygon in coordinates
        )
    return False


def make_geo_point(longitude: Any, latitude: Any) -> Optional[Dict[str, Any]]:
    if not _is_lon_lat_pair([longitude, latitude]):
        return None
    return {"type": "Point", "coordinates": [float(longitude), float(latitude)]}


def normalize_geometry(value: Any) -> Optional[Dict[str, Any]]:
    if validate_geojson_geometry(value):
        return value
    if _is_lon_lat_pair(value):
        return make_geo_point(value[0], value[1])
    if isinstance(value, dict):
        longitude = value.get("longitude", value.get("lon", value.get("lng")))
        latitude = value.get("latitude", value.get("lat"))
        point = make_geo_point(longitude, latitude)
        if point:
            return point
    return None


def extract_geometry(properties: Dict[str, Any], geometry_field: str = "geometry") -> Optional[Dict[str, Any]]:
    if not isinstance(properties, dict):
        return None

    for candidate in [geometry_field, "geometry", "location", "geojson"]:
        if candidate in properties:
            geometry = normalize_geometry(properties.get(candidate))
            if geometry:
                return geometry

    longitude = properties.get("longitude", properties.get("lon", properties.get("lng")))
    latitude = properties.get("latitude", properties.get("lat"))
    return make_geo_point(longitude, latitude)


def geometry_bbox(geometry: Dict[str, Any]) -> Optional[List[float]]:
    points = list(_iter_positions((geometry or {}).get("coordinates")))
    if not points:
        return None
    lons = [point[0] for point in points]
    lats = [point[1] for point in points]
    return [min(lons), min(lats), max(lons), max(lats)]


def geometry_reference_point(geometry: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if not validate_geojson_geometry(geometry):
        return None
    if geometry.get("type") == "Point":
        lon, lat = geometry["coordinates"][:2]
        return float(lon), float(lat)

    bbox = geometry_bbox(geometry)
    if not bbox:
        return None
    return (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2


def haversine_distance_meters(point_a: Tuple[float, float], point_b: Tuple[float, float]) -> float:
    lon1, lat1 = point_a
    lon2, lat2 = point_b
    lat1_rad = math.radians(lat1)
    lat2_rad = math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lon = math.radians(lon2 - lon1)
    a = math.sin(delta_lat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(delta_lon / 2) ** 2
    return 2 * EARTH_RADIUS_METERS * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _bbox_intersects(left: List[float], right: List[float]) -> bool:
    return not (
        left[2] < right[0]
        or left[0] > right[2]
        or left[3] < right[1]
        or left[1] > right[3]
    )


def _point_in_bbox(point: Tuple[float, float], bbox: List[float]) -> bool:
    lon, lat = point
    return bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def _point_in_ring(point: Tuple[float, float], ring: List[List[float]]) -> bool:
    lon, lat = point
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        lon_i, lat_i = float(ring[i][0]), float(ring[i][1])
        lon_j, lat_j = float(ring[j][0]), float(ring[j][1])
        crosses = (lat_i > lat) != (lat_j > lat)
        if crosses:
            intersect_lon = (lon_j - lon_i) * (lat - lat_i) / ((lat_j - lat_i) or 1e-12) + lon_i
            if lon < intersect_lon:
                inside = not inside
        j = i
    return inside


def point_in_polygon(point: Tuple[float, float], polygon: Dict[str, Any]) -> bool:
    if not validate_geojson_geometry(polygon) or polygon.get("type") != "Polygon":
        return False
    rings = polygon["coordinates"]
    if not _point_in_ring(point, rings[0]):
        return False
    return not any(_point_in_ring(point, hole) for hole in rings[1:])


def bbox_to_polygon(bbox: List[float]) -> Dict[str, Any]:
    west, south, east, north = [float(item) for item in bbox]
    return {
        "type": "Polygon",
        "coordinates": [[
            [west, south],
            [east, south],
            [east, north],
            [west, north],
            [west, south],
        ]],
    }


def _utm_zone_for_lon_lat(longitude: float, latitude: float) -> int:
    zone = int((longitude + 180) / 6) + 1
    zone = max(1, min(zone, 60))
    if 56 <= latitude < 64 and 3 <= longitude < 12:
        return 32
    if 72 <= latitude < 84:
        if 0 <= longitude < 9:
            return 31
        if 9 <= longitude < 21:
            return 33
        if 21 <= longitude < 33:
            return 35
        if 33 <= longitude < 42:
            return 37
    return zone


def _latitude_band(latitude: float) -> str:
    if not -80 <= latitude <= 84:
        raise ValueError("MGRS latitude must be between -80 and 84 degrees")
    index = min(int((latitude + 80) / 8), len(LATITUDE_BANDS) - 1)
    return LATITUDE_BANDS[index]


def _latitude_band_min(band: str) -> float:
    band = band.upper()
    if band not in LATITUDE_BANDS:
        raise ValueError(f"Invalid MGRS latitude band '{band}'")
    return -80 + LATITUDE_BANDS.index(band) * 8


def _utm_central_meridian(zone: int) -> float:
    return math.radians((zone - 1) * 6 - 180 + 3)


def latlon_to_utm(latitude: float, longitude: float, zone: Optional[int] = None) -> Dict[str, Any]:
    if not -80 <= latitude <= 84:
        raise ValueError("UTM/MGRS latitude must be between -80 and 84 degrees")
    if not -180 <= longitude <= 180:
        raise ValueError("Longitude must be between -180 and 180 degrees")

    zone = zone or _utm_zone_for_lon_lat(longitude, latitude)
    e2 = WGS84_F * (2 - WGS84_F)
    ep2 = e2 / (1 - e2)
    lat_rad = math.radians(latitude)
    lon_rad = math.radians(longitude)
    lon0 = _utm_central_meridian(zone)

    sin_lat = math.sin(lat_rad)
    cos_lat = math.cos(lat_rad)
    tan_lat = math.tan(lat_rad)
    n = WGS84_A / math.sqrt(1 - e2 * sin_lat * sin_lat)
    t = tan_lat * tan_lat
    c = ep2 * cos_lat * cos_lat
    a = cos_lat * (lon_rad - lon0)
    m = WGS84_A * (
        (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 ** 3 / 256) * lat_rad
        - (3 * e2 / 8 + 3 * e2 * e2 / 32 + 45 * e2 ** 3 / 1024) * math.sin(2 * lat_rad)
        + (15 * e2 * e2 / 256 + 45 * e2 ** 3 / 1024) * math.sin(4 * lat_rad)
        - (35 * e2 ** 3 / 3072) * math.sin(6 * lat_rad)
    )

    easting = UTM_K0 * n * (
        a
        + (1 - t + c) * a ** 3 / 6
        + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * a ** 5 / 120
    ) + 500000
    northing = UTM_K0 * (
        m
        + n * tan_lat * (
            a * a / 2
            + (5 - t + 9 * c + 4 * c * c) * a ** 4 / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * a ** 6 / 720
        )
    )
    southern = latitude < 0
    if southern:
        northing += 10000000

    return {"zone": zone, "easting": easting, "northing": northing, "southern": southern}


def utm_to_latlon(zone: int, easting: float, northing: float, southern: bool = False) -> Tuple[float, float]:
    e2 = WGS84_F * (2 - WGS84_F)
    ep2 = e2 / (1 - e2)
    x = easting - 500000
    y = northing - (10000000 if southern else 0)

    m = y / UTM_K0
    mu = m / (WGS84_A * (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    j1 = 3 * e1 / 2 - 27 * e1 ** 3 / 32
    j2 = 21 * e1 * e1 / 16 - 55 * e1 ** 4 / 32
    j3 = 151 * e1 ** 3 / 96
    j4 = 1097 * e1 ** 4 / 512
    fp = mu + j1 * math.sin(2 * mu) + j2 * math.sin(4 * mu) + j3 * math.sin(6 * mu) + j4 * math.sin(8 * mu)

    sin_fp = math.sin(fp)
    cos_fp = math.cos(fp)
    tan_fp = math.tan(fp)
    c1 = ep2 * cos_fp * cos_fp
    t1 = tan_fp * tan_fp
    n1 = WGS84_A / math.sqrt(1 - e2 * sin_fp * sin_fp)
    r1 = WGS84_A * (1 - e2) / ((1 - e2 * sin_fp * sin_fp) ** 1.5)
    d = x / (n1 * UTM_K0)

    lat = fp - (n1 * tan_fp / r1) * (
        d * d / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * ep2) * d ** 4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * ep2 - 3 * c1 * c1) * d ** 6 / 720
    )
    lon = _utm_central_meridian(zone) + (
        d
        - (1 + 2 * t1 + c1) * d ** 3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * ep2 + 24 * t1 * t1) * d ** 5 / 120
    ) / cos_fp

    return math.degrees(lat), math.degrees(lon)


def encode_mgrs(latitude: float, longitude: float, precision: int = 5) -> Dict[str, Any]:
    precision = max(0, min(int(precision), 5))
    utm = latlon_to_utm(latitude, longitude)
    zone = int(utm["zone"])
    band = _latitude_band(latitude)
    easting = float(utm["easting"])
    northing = float(utm["northing"])
    easting_set = MGRS_EASTING_SETS[(zone - 1) % 3]
    easting_index = int(easting / 100000) - 1
    easting_index = max(0, min(easting_index, len(easting_set) - 1))
    column_letter = easting_set[easting_index]
    northing_offset = 5 if zone % 2 == 0 else 0
    row_letter = MGRS_NORTHING_LETTERS[(int(northing / 100000) + northing_offset) % 20]

    scale = 10 ** (5 - precision)
    easting_remainder = int(easting % 100000)
    northing_remainder = int(northing % 100000)
    easting_digits = str(easting_remainder // scale).zfill(precision) if precision else ""
    northing_digits = str(northing_remainder // scale).zfill(precision) if precision else ""
    compact = f"{zone}{band}{column_letter}{row_letter}{easting_digits}{northing_digits}"
    formatted = f"{zone}{band} {column_letter}{row_letter}"
    if precision:
        formatted = f"{formatted} {easting_digits} {northing_digits}"

    return {
        "mgrs": compact,
        "formatted": formatted,
        "zone": zone,
        "band": band,
        "latitude": float(latitude),
        "longitude": float(longitude),
        "precision": precision,
        "utm": {
            "zone": zone,
            "easting": round(easting, 3),
            "northing": round(northing, 3),
            "southern": bool(utm["southern"]),
        },
    }


def decode_mgrs(mgrs: str, *, center: bool = True) -> Dict[str, Any]:
    compact = re.sub(r"\s+", "", mgrs or "").upper()
    match = re.fullmatch(r"(\d{1,2})([C-HJ-NP-X])([A-HJ-NP-Z]{2})(\d*)", compact)
    if not match:
        raise ValueError("MGRS value must start with zone, latitude band, and 100km square letters")

    zone = int(match.group(1))
    if zone < 1 or zone > 60:
        raise ValueError("MGRS zone must be between 1 and 60")
    band = match.group(2)

    column_letter = match.group(3)[0]
    row_letter = match.group(3)[1]
    digits = match.group(4)
    if column_letter in {"I", "O"} or row_letter in {"I", "O"}:
        raise ValueError("MGRS square letters cannot contain I or O")
    if not digits.isdigit() or len(digits) % 2 != 0 or len(digits) > 10:
        raise ValueError("MGRS numeric precision must contain an even number of up to 10 digits")

    easting_set = MGRS_EASTING_SETS[(zone - 1) % 3]
    if column_letter not in easting_set:
        raise ValueError(f"MGRS column letter '{column_letter}' is not valid for zone {zone}")
    if row_letter not in MGRS_NORTHING_LETTERS:
        raise ValueError(f"MGRS row letter '{row_letter}' is not valid")

    precision = len(digits) // 2
    resolution = 10 ** (5 - precision)
    easting_digits = digits[:precision]
    northing_digits = digits[precision:]
    easting = (easting_set.index(column_letter) + 1) * 100000
    northing_offset = 5 if zone % 2 == 0 else 0
    northing = ((MGRS_NORTHING_LETTERS.index(row_letter) - northing_offset) % 20) * 100000
    if precision:
        easting += int(easting_digits) * resolution
        northing += int(northing_digits) * resolution
    if center and resolution:
        easting += resolution / 2
        northing += resolution / 2

    band_min_lat = _latitude_band_min(band)
    band_min_utm = latlon_to_utm(band_min_lat, (zone - 1) * 6 - 180 + 3, zone=zone)
    min_northing = float(band_min_utm["northing"])
    while northing < min_northing:
        northing += 2000000

    southern = band < "N"
    latitude, longitude = utm_to_latlon(zone, easting, northing, southern=southern)
    bbox = None
    if resolution:
        sw_lat, sw_lon = utm_to_latlon(zone, easting - (resolution / 2 if center else 0), northing - (resolution / 2 if center else 0), southern=southern)
        ne_lat, ne_lon = utm_to_latlon(zone, easting + (resolution / 2 if center else resolution), northing + (resolution / 2 if center else resolution), southern=southern)
        bbox = [min(sw_lon, ne_lon), min(sw_lat, ne_lat), max(sw_lon, ne_lon), max(sw_lat, ne_lat)]

    encoded = encode_mgrs(latitude, longitude, precision=precision)
    return {
        "mgrs": compact,
        "formatted": encoded["formatted"],
        "zone": zone,
        "band": band,
        "latitude": latitude,
        "longitude": longitude,
        "precision": precision,
        "bbox": bbox,
        "utm": {
            "zone": zone,
            "easting": round(easting, 3),
            "northing": round(northing, 3),
            "southern": southern,
        },
    }


def _record_value(record: Dict[str, Any], field: str) -> Any:
    if field in record:
        return record.get(field)

    if field.startswith("properties."):
        value: Any = record.get("properties", {})
        path = field.split(".")[1:]
    elif field.startswith("lineage."):
        value = record.get("lineage", {})
        path = field.split(".")[1:]
    else:
        value = record.get("properties", {})
        path = field.split(".")

    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _normalize_filters(filters: Any) -> List[Dict[str, Any]]:
    if not filters:
        return []

    normalized: List[Dict[str, Any]] = []
    if isinstance(filters, list):
        for item in filters:
            if not isinstance(item, dict) or "field" not in item:
                continue
            if "op" in item:
                normalized.append({
                    "field": item["field"],
                    "op": item.get("op", "equals"),
                    "value": item.get("value"),
                })
                continue
            for op in ("equals", "not_equals", "contains", "exists", "gt", "gte", "lt", "lte", "in", "regex"):
                if op in item:
                    normalized.append({"field": item["field"], "op": op, "value": item[op]})
                    break
        return normalized

    if isinstance(filters, dict):
        for field, expression in filters.items():
            if isinstance(expression, dict):
                for op, value in expression.items():
                    normalized.append({"field": field, "op": op, "value": value})
            else:
                normalized.append({"field": field, "op": "equals", "value": expression})

    return normalized


def _compare_filter(value: Any, op: str, expected: Any) -> bool:
    if op in {"equals", "eq", "=="}:
        return value == expected
    if op in {"not_equals", "neq", "!="}:
        return value != expected
    if op == "contains":
        if isinstance(value, list):
            return expected in value
        return str(expected).lower() in str(value or "").lower()
    if op == "exists":
        return (value is not None) == bool(expected)
    if op == "in":
        return value in (expected or [])
    if op == "regex":
        return bool(re.search(str(expected), str(value or "")))

    try:
        left = float(value)
        right = float(expected)
    except (TypeError, ValueError):
        return False

    if op in {"gt", ">"}:
        return left > right
    if op in {"gte", ">="}:
        return left >= right
    if op in {"lt", "<"}:
        return left < right
    if op in {"lte", "<="}:
        return left <= right
    return False


def _object_to_dict(obj: models.ObjectInstance, *, include_lineage: bool = True) -> Dict[str, Any]:
    payload = {
        "id": obj.id,
        "project_id": obj.project_id,
        "object_type_id": obj.object_type_id,
        "properties": obj.properties or {},
        "source_asset_id": obj.source_asset_id,
        "created_at": obj.created_at,
        "updated_at": obj.updated_at,
    }
    if include_lineage:
        payload["lineage"] = obj.lineage or {}
    return payload


def _link_to_dict(link: models.LinkInstance) -> Dict[str, Any]:
    return {
        "id": link.id,
        "project_id": link.project_id,
        "link_type_id": link.link_type_id,
        "source_object_id": link.source_object_id,
        "target_object_id": link.target_object_id,
        "properties": link.properties or {},
        "created_at": link.created_at,
    }


# Fields that live at the top level of an object row (not inside `properties`),
# and a conservative identifier pattern — used to decide which equality predicates
# can be safely narrowed in SQL.
_SAFE_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# `project_id` belongs here because `_record_value` resolves a bare field name
# against the record's top level first, and the record carries it. Without it a
# filter named `project_id` is matched against the row's own column in Python
# while the pushdown looks for it inside `properties`, and the two disagree.
_RESERVED_TOP = {"id", "project_id", "object_type_id", "source_asset_id",
                 "created_at", "updated_at", "lineage", "properties"}


def _equality_variants(value: Any) -> List[Any]:
    """JSON scalars that Python's ``==`` cannot tell apart from ``value``.

    Measured against PostgreSQL 15.8 rather than assumed: ``'true'::jsonb =
    '1'::jsonb`` is false, while Python holds ``True == 1``. Pushing a bare
    equality down would therefore drop rows whose property is stored in the
    other form. Matching both forms restores agreement.

    SQLite needs no expansion -- ``json_extract`` yields 1 for a stored ``true``
    and Python binds ``True`` as 1, verified across the same cases -- but
    emitting the same condition twice there is harmless and keeps one path.
    """
    if isinstance(value, bool):
        return [value, int(value)]
    if isinstance(value, int) and value in (0, 1):
        return [value, bool(value)]
    return [value]


def _dialect_name(db: Session) -> Optional[str]:
    try:
        return db.get_bind().dialect.name
    except Exception:
        return None


def _pushdown_conditions(db: Session, normalized_filters: List[Dict[str, Any]]):
    """SQL conditions for the predicates that can be evaluated in the database.

    Returns ``(conditions, exact)``. ``exact`` is True only when *every*
    predicate was translated, which is what lets the caller push ``LIMIT`` down
    and skip the Python pass entirely. When it is False the conditions are a
    superset pre-filter and the Python pass stays authoritative, so the rows
    returned are identical either way.

    Only ``equals`` and ``exists`` are translated, and only for scalars. The
    ordered comparisons look translatable and are not: ``_compare_filter``
    coerces both sides with ``float()``, so the string ``"5"`` compares greater
    than 3 in Python while no SQL dialect agrees. Translating them would change
    which rows come back, and a read-path change that silently alters results is
    worse than a slow read. They stay in the Python pass, which now streams.

    Both dialects are covered. Postgres was previously skipped entirely with a
    comment calling it a later hardening step, which meant the production
    dialect was the unoptimized one -- and the one where the object type is
    materialized in full for any filter at all.
    """
    dialect = _dialect_name(db)
    if dialect not in {"sqlite", "postgresql"}:
        return [], False

    conditions = []
    translated = 0
    properties = models.ObjectInstance.properties
    for item in normalized_filters:
        field = item["field"]
        value = item.get("value")
        op = item["op"]
        if not isinstance(field, str) or not _SAFE_FIELD.match(field) or field in _RESERVED_TOP:
            continue
        if op in {"equals", "eq", "=="}:
            if not isinstance(value, (str, int, float, bool)):  # excludes None/list/dict
                continue
            variants = _equality_variants(value)
            if dialect == "sqlite":
                column = func.json_extract(properties, "$." + field)
                alternatives = [column == variant for variant in variants]
            else:
                # Containment, not `->>`. `->>` renders the value as text, so
                # `('{"a":1}'::jsonb->>'a') = '1'` is true where Python holds
                # `1 != "1"` -- it would match rows Python rejects. Containment
                # compares JSON to JSON, is exact for a scalar member (verified:
                # `{"a":[1,2]} @> {"a":1}` is false, so it does not reach into
                # nested arrays), and can use a GIN index.
                #
                # `@>` is spelled out rather than reached through `.contains()`.
                # The column is `JSON().with_variant(JSONB(), "postgresql")`, so
                # its Python-side comparator is JSON, which has no containment
                # operator -- `.contains()` silently resolves to the generic
                # string LIKE and Postgres rejects the statement. It fails loudly
                # here, but only on Postgres, because SQLite never reaches this
                # branch.
                alternatives = [
                    properties.op("@>", is_comparison=True)(
                        type_coerce({field: variant}, JSONB))
                    for variant in variants
                ]
            conditions.append(sqlalchemy_or(*alternatives) if len(alternatives) > 1
                              else alternatives[0])
            translated += 1
        elif op == "exists":
            # `_compare_filter` treats a JSON null as absent, and both of these
            # yield SQL NULL for a JSON null, so the semantics line up.
            if dialect == "sqlite":
                present = func.json_extract(properties, "$." + field).isnot(None)
            else:
                # Same reason as `@>` above: the column's Python-side type is
                # JSON, so `properties[field].astext` does not exist. The jsonb
                # function is explicit and returns NULL for both a missing key
                # and a stored JSON null, which is exactly how `_compare_filter`
                # treats them.
                present = func.jsonb_extract_path_text(properties, field).isnot(None)
            conditions.append(present if bool(value) else sqlalchemy_not(present))
            translated += 1

    return conditions, bool(normalized_filters) and translated == len(normalized_filters)


# Rows are pulled in batches and rejected rows are dropped from the identity map
# as they go, so a scan costs a batch of memory rather than an object type of it.
_STREAM_BATCH = 1_000

_METRES_PER_DEGREE_LATITUDE = 111_320.0


def _point_coordinate_expressions(dialect: str, geometry_field: str):
    """(longitude, latitude) as SQL floats, NULL where the row cannot be judged.

    Condition B4. Only point-shaped geometry is recognised, in the two forms the
    fixture and the product actually store: a GeoJSON Point under the configured
    geometry field, and bare ``longitude``/``latitude`` scalars.

    The type checks are not decoration. A Polygon's ``coordinates[0]`` is an
    array, and casting that to a float aborts the whole statement in Postgres --
    so the cast only happens where the value is known to be a number. Every
    other shape yields NULL, and the caller turns NULL into "cannot judge here",
    which keeps the pre-filter a superset. ``extract_geometry`` also accepts
    ``location``, ``geojson`` and ``lon``/``lng`` aliases; those are left to the
    Python pass rather than enumerated here, on the same principle.
    """
    properties = models.ObjectInstance.properties

    if dialect == "sqlite":
        def coordinate(index: int, scalar: str):
            geo_path = f"$.{geometry_field}.coordinates[{index}]"
            scalar_path = f"$.{scalar}"
            return case(
                (func.json_type(properties, geo_path).in_(("integer", "real")),
                 func.json_extract(properties, geo_path)),
                (func.json_type(properties, scalar_path).in_(("integer", "real")),
                 func.json_extract(properties, scalar_path)),
                else_=null(),
            )
        return coordinate(0, "longitude"), coordinate(1, "latitude")

    # `jsonb_extract_path_text` rather than `.astext` on the extracted value.
    # This column is `JSON().with_variant(JSONB())`, so nothing SQLAlchemy hands
    # back from it carries the JSONB comparator -- not the column, not an index
    # expression, not a function result. Three separate attempts to use that API
    # here failed, each only on Postgres. The explicit functions always work.
    def coordinate(index: int, scalar: str):
        geo = func.jsonb_extract_path(properties, geometry_field, "coordinates", str(index))
        scalar_value = func.jsonb_extract_path(properties, scalar)
        return case(
            (func.jsonb_typeof(geo) == "number",
             cast(func.jsonb_extract_path_text(
                 properties, geometry_field, "coordinates", str(index)), Float)),
            (func.jsonb_typeof(scalar_value) == "number",
             cast(func.jsonb_extract_path_text(properties, scalar), Float)),
            else_=null(),
        )
    return coordinate(0, "longitude"), coordinate(1, "latitude")


# `extract_geometry` consults these before falling back to longitude/latitude
# scalars, and the materialized bounds are computed with that same default
# precedence. A query naming some other field is asking about geometry the
# stored bounds do not describe, so it must not use them.
_DEFAULT_GEOMETRY_FIELDS = {"geometry", "location", "geojson"}


def backfill_geo_bounds(db: Session, *, object_type_id: Optional[str] = None,
                        batch: int = 1000) -> int:
    """Compute the stored extent for rows that never got one, and return how many.

    Needed after any load that bypasses the ORM -- a Core bulk insert, a COPY, a
    restore from a dump taken before this column existed. Until it runs, those
    rows are marked unindexed and spatial queries fall back to scanning, which
    is slower and correct; after it, they are indexed and the query is fast and
    correct. At no point are they invisible.
    """
    updated = 0
    while True:
        query = db.query(models.ObjectInstance).filter(
            models.ObjectInstance.geo_indexed.is_(False))
        if object_type_id is not None:
            query = query.filter(models.ObjectInstance.object_type_id == object_type_id)
        rows = query.limit(batch).all()
        if not rows:
            return updated
        for row in rows:
            bounds = bounds_of(row.properties)
            (row.geo_min_lon, row.geo_min_lat,
             row.geo_max_lon, row.geo_max_lat) = bounds or (None, None, None, None)
            row.geo_indexed = True
            updated += 1
        db.commit()


def _geo_bounds_complete(db: Session, object_type_id: str) -> bool:
    """Whether every row of this type has a computed extent.

    One indexed existence check. If anything is unindexed the caller must scan,
    because for those rows NULL bounds carry no information -- and answering
    quickly from data that does not exist is the failure this guards against.
    """
    return not db.query(
        db.query(models.ObjectInstance)
        .filter(models.ObjectInstance.object_type_id == object_type_id,
                models.ObjectInstance.geo_indexed.is_(False))
        .exists()
    ).scalar()


def _materialized_bbox_condition(db: Session, geometry_field: str, bounds: Optional[List[float]]):
    """Intersect the query box with the stored extent, as a plain conjunction.

    This is what closes B4. The expression pre-filter below is correct but
    carries an ``OR unjudgeable`` disjunct for geometry SQL cannot parse, and
    that disjunct measured a sixteen-fold cost by preventing an index scan.
    Bounds computed on write are comparable for every shape, so no disjunct is
    needed and the planner can use `ix_object_instances_geo_bounds_gist`.

    Excluding NULL bounds is not a shortcut: NULL means the row has no geometry,
    and `spatial_query_objects` skips exactly those rows anyway.

    Standard box intersection -- two boxes overlap unless one is entirely to one
    side of the other -- so this is a superset of every predicate the Python
    pass applies, including a radius, whose reference point lies inside the
    object's own extent.
    """
    if not bounds or len(bounds) != 4:
        return None
    if geometry_field not in _DEFAULT_GEOMETRY_FIELDS:
        return None
    west, south, east, north = (float(value) for value in bounds)
    if west > east:
        return None  # crosses the antimeridian

    min_lon = models.ObjectInstance.geo_min_lon
    min_lat = models.ObjectInstance.geo_min_lat
    max_lon = models.ObjectInstance.geo_max_lon
    max_lat = models.ObjectInstance.geo_max_lat

    if _dialect_name(db) == "postgresql":
        # Spelled as a box overlap, because that is what the GiST index in
        # `0039_object_geo_bounds` is built over. The four range comparisons
        # below are logically identical and the planner will not match them to
        # that index -- a btree cannot answer a two-sided interval intersection
        # selectively, which is the whole reason the index is GiST.
        #
        # The IS NOT NULL is not redundant either: the index is partial on that
        # predicate, and the planner has to be able to prove it to use it.
        stored = func.box(func.point(min_lon, min_lat), func.point(max_lon, max_lat))
        wanted = func.box(func.point(west, south), func.point(east, north))
        return and_(min_lon.isnot(None),
                    stored.op("&&", is_comparison=True)(wanted))

    return and_(min_lon <= east, max_lon >= west,
                min_lat <= north, max_lat >= south)


def _bbox_prefilter(db: Session, geometry_field: str, bounds: Optional[List[float]]):
    """A SQL condition selecting a superset of rows whose point lies in ``bounds``.

    Returns None when no safe condition can be built, in which case the caller
    scans as before. Refusing is always correct here; a pre-filter that is not a
    superset silently loses rows.
    """
    if not bounds or len(bounds) != 4:
        return None
    dialect = _dialect_name(db)
    if dialect not in {"sqlite", "postgresql"}:
        return None
    if not isinstance(geometry_field, str) or not _SAFE_FIELD.match(geometry_field):
        return None

    west, south, east, north = (float(value) for value in bounds)
    if west > east:
        return None  # crosses the antimeridian; two ranges, not one. Not worth the risk.

    longitude, latitude = _point_coordinate_expressions(dialect, geometry_field)
    inside = and_(longitude >= west, longitude <= east,
                  latitude >= south, latitude <= north)
    unjudgeable = or_(longitude.is_(None), latitude.is_(None))
    return or_(inside, unjudgeable)


def _radius_bounds(centre: Tuple[float, float], radius_meters: float) -> Optional[List[float]]:
    """The bounding box enclosing a circle, or None where the box is unreliable.

    Near the poles a metre of longitude spans an unbounded number of degrees, and
    a box derived there can exclude points the haversine would accept. The
    Python pass is correct without any of this, so the answer there is to
    decline rather than approximate.
    """
    longitude, latitude = centre
    if abs(latitude) > 85.0:
        return None
    delta_latitude = radius_meters / _METRES_PER_DEGREE_LATITUDE
    cosine = math.cos(math.radians(latitude))
    if cosine < 1e-6:
        return None
    delta_longitude = radius_meters / (_METRES_PER_DEGREE_LATITUDE * cosine)
    west, east = longitude - delta_longitude, longitude + delta_longitude
    if west < -180.0 or east > 180.0:
        return None  # wraps; see the antimeridian note above
    return [west, latitude - delta_latitude, east, latitude + delta_latitude]


# Exactly what `_object_to_dict` reads. Selecting columns rather than entities
# keeps a scan out of the session's identity map altogether.
_OBJECT_COLUMNS = (
    models.ObjectInstance.id,
    models.ObjectInstance.project_id,
    models.ObjectInstance.object_type_id,
    models.ObjectInstance.properties,
    models.ObjectInstance.source_asset_id,
    models.ObjectInstance.created_at,
    models.ObjectInstance.updated_at,
    models.ObjectInstance.lineage,
)


def _stream_object_rows(
    db: Session,
    query,
    normalized_filters: List[Dict[str, Any]],
) -> Iterable[Any]:
    """Yield rows satisfying the residual predicates without materializing the scan.

    ``query.all()`` was what made every filtered read cost the object type: it
    built an ORM instance for every row before anything was filtered or limited.
    Streaming keeps the same rows in the same order and the same Python
    semantics, but the caller decides how many to hold.

    Columns, not entities, and deliberately so. The first version streamed
    entities and expunged the rejects, because ``yield_per`` still registers
    each instance in the identity map. That bounded memory and introduced a
    worse problem: expunging detaches an instance the *caller* may be holding
    from an earlier query, so a read could silently sever a pending write. A
    column query never enters the identity map, so there is nothing to expunge
    and nothing to detach.

    The rows returned carry the same attribute names, which is all
    `_object_to_dict` and every caller of this ever used.
    """
    source = (query.with_entities(*_OBJECT_COLUMNS)
              .execution_options(stream_results=True)
              .yield_per(_STREAM_BATCH))
    if not normalized_filters:
        yield from source
        return
    for row in source:
        record = _object_to_dict(row, include_lineage=True)
        if all(
            _compare_filter(
                _record_value(record, item["field"]),
                item["op"],
                item.get("value"),
            )
            for item in normalized_filters
        ):
            yield row


def _object_base_query(db: Session, *, object_type_id: str, project_id: Optional[str] = None,
                       object_type_ids: Optional[Sequence[str]] = None):
    """The type-scoped query, after confirming the object type exists.

    `object_type_ids`, when given, is the set the query covers in place of the named type alone:
    the type and its subtypes (`type_hierarchy.with_subtypes`, D7).
    """
    type_query = db.query(models.ObjectType).filter(models.ObjectType.id == object_type_id)
    if project_id is not None:
        type_query = type_query.filter(models.ObjectType.project_id == project_id)
    if not type_query.first():
        raise ValueError(f"ObjectType '{object_type_id}' not found")
    query = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.object_type_id.in_(list(object_type_ids)) if object_type_ids
        else models.ObjectInstance.object_type_id == object_type_id
    )
    if project_id is not None:
        query = query.filter(models.ObjectInstance.project_id == project_id)
    return query


def _prepared_object_query(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
    object_type_ids: Optional[Sequence[str]] = None,
):
    """The type-scoped query with pushdown applied, plus the residual predicates.

    Returns ``(query, residual, exact)``. When ``exact`` is True the residual is
    empty and the query alone selects exactly the matching rows, so the caller
    may apply ``LIMIT``/``OFFSET`` and ``count(*)`` in SQL. Otherwise the
    residual must be applied in Python over a stream.
    """
    normalized = _normalize_filters(filters)
    query = _object_base_query(db, object_type_id=object_type_id, project_id=project_id,
                               object_type_ids=object_type_ids)
    conditions, exact = _pushdown_conditions(db, normalized)
    for condition in conditions:
        query = query.filter(condition)
    return query, ([] if exact else normalized), exact


def iter_object_rows(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
) -> Iterable[models.ObjectInstance]:
    """Stream matching object rows.

    This replaces ``_query_object_rows``, which returned a list and so cost one
    object type of memory per call however few rows the caller went on to use.
    Every caller here consumes the stream without retaining it, which is what
    makes a filtered read, a facet aggregation and a spatial query cost a batch
    instead of a table.
    """
    query, residual, _ = _prepared_object_query(
        db, object_type_id=object_type_id, project_id=project_id, filters=filters)
    return _stream_object_rows(db, query, residual)


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{int(offset)}".encode()).decode()


def _decode_cursor(cursor: Optional[str]) -> int:
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        if raw.startswith("o:"):
            return max(0, int(raw[2:]))
    except Exception:
        pass
    return 0


def query_object_set(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
    limit: int = 100,
    offset: int = 0,
    cursor: Optional[str] = None,
    with_total: bool = True,
    max_total: Optional[int] = None,
    include_lineage: bool = True,
    object_type_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Read a page of an object set.

    `max_total` bounds what an exact total costs. Counting every match is the
    single most expensive thing this function does: at ten million objects a
    filter matching 500,000 rows costs 621.9 ms with the total and 1.8 ms
    without it, so the count is 345 times the page it accompanies. Passing a cap
    stops the count there and sets `total_is_capped`, which is the arrangement
    condition B3 asks for -- a total that is either exact or honestly labelled
    as a floor.

    Left at None the behaviour is unchanged, so no existing caller silently
    starts receiving a different number.

    `object_type_ids` widens the read to the named type and its subtypes (D7); the page, the
    total and the cursor then count that whole set. Left at None, only the named type is read.
    """
    start = _decode_cursor(cursor) if cursor else max(0, int(offset or 0))
    bounded_limit = max(0, min(int(limit), 10000))
    query, residual, exact = _prepared_object_query(
        db, object_type_id=object_type_id, project_id=project_id, filters=filters,
        object_type_ids=object_type_ids)

    total_is_capped = False
    if not residual:
        # Every predicate reached SQL (or there were none), so the page and the
        # total come from the database. Order-free offset/limit returns
        # insertion order on both dialects, matching the previous output.
        if not with_total:
            total = None
        elif max_total is None:
            total = query.count()
        else:
            # Count a bounded window rather than the whole match set. The
            # database stops after max_total + 1 rows, so the cost no longer
            # follows how many objects happen to match.
            window = query.with_entities(literal(1)).limit(max_total + 1).subquery()
            total = db.query(func.count()).select_from(window).scalar() or 0
            if total > max_total:
                total, total_is_capped = max_total, True
        selected = (query.with_entities(*_OBJECT_COLUMNS)
                    .offset(start).limit(bounded_limit).all()) if bounded_limit else []
    else:
        # A predicate SQL cannot express exactly. The Python pass stays
        # authoritative, but it runs over a stream and holds only the page, so
        # the cost is the scan rather than the scan plus a copy of the type.
        selected = []
        matched = 0
        window_end = start + bounded_limit
        for row in _stream_object_rows(db, query, residual):
            if bounded_limit and start <= matched < window_end:
                selected.append(row)
            matched += 1
            # The total is the only reason to keep reading past the page. Asked
            # for none, this stops at the page; given a cap, it stops there.
            if not with_total and matched >= window_end:
                break
            if with_total and max_total is not None and matched > max_total:
                total_is_capped = True
                break
        total = matched if with_total else None
        if total_is_capped:
            total = max_total

    next_cursor = (
        _encode_cursor(start + len(selected))
        if bounded_limit and len(selected) == bounded_limit
        and (total is None or start + len(selected) < total)
        else None
    )
    response: Dict[str, Any] = {
        "object_type_id": object_type_id,
        "filters": filters or {},
        "count": len(selected),
        "objects": [_object_to_dict(row, include_lineage=include_lineage) for row in selected],
        "next_cursor": next_cursor,
    }
    if with_total:
        response["total"] = total
        # Always present alongside a total, never only when true: a field that
        # appears only in the capped case reads as absent rather than false, and
        # a caller cannot tell "exact" from "the server did not say".
        response["total_is_capped"] = total_is_capped
    return response


def _group_key_expressions(dialect: str, group_by: str):
    """(json type, group value) for a top-level property, per dialect."""
    properties = models.ObjectInstance.properties
    if dialect == "sqlite":
        path = "$." + group_by
        return (func.json_type(properties, path), func.json_extract(properties, path))
    return (
        func.jsonb_typeof(func.jsonb_extract_path(properties, group_by)),
        func.jsonb_extract_path_text(properties, group_by),
    )


# JSON types whose Python `str()` the database cannot reproduce. A dict grouped
# in Python keys on its repr -- "{'a': 1}" -- and no dialect renders that, so a
# group set containing one falls back to the streaming pass rather than
# returning different keys.
_UNGROUPABLE_JSON_TYPES = {"object", "array"}


def _python_group_key(json_type: Optional[str], value: Any) -> Optional[str]:
    """The key the Python pass would have produced, or None if it cannot be known."""
    if json_type is None or json_type == "null":
        return "null"
    if json_type in _UNGROUPABLE_JSON_TYPES:
        return None
    if json_type in {"boolean", "true", "false"}:
        # Python renders booleans "True"/"False"; every dialect renders them
        # lowercase, and SQLite hands back 1/0 besides.
        if json_type == "true":
            return "True"
        if json_type == "false":
            return "False"
        return "True" if value in (True, 1, "true") else "False"
    if value is None:
        return "null"
    return str(value)


def _sql_group_counts(db: Session, query, group_by: Optional[str]) -> Optional[Dict[str, int]]:
    """Group counts computed by the database, or None when it cannot be trusted to match.

    This is condition B3. The Python pass below is correct and bounded, but it
    still carries every row of the object type into Python to produce a handful
    of numbers -- 138 seconds at ten million objects. A `GROUP BY` costs one
    scan inside the database and returns as many rows as there are groups.

    Deliberately narrow: counts only, no metrics, a single top-level property,
    and no residual predicates. Each of those is a place where SQL and
    `_compare_filter`/`str()` could disagree, and a faster aggregate that
    returns different numbers is not an improvement. Anything outside the narrow
    case returns None and the caller streams.
    """
    dialect = _dialect_name(db)
    if dialect not in {"sqlite", "postgresql"}:
        return None
    if group_by is not None and (
        not isinstance(group_by, str)
        or not _SAFE_FIELD.match(group_by)
        or group_by in _RESERVED_TOP
    ):
        return None

    if group_by is None:
        return {"all": query.count()}

    type_expr, key_expr = _group_key_expressions(dialect, group_by)
    rows = query.with_entities(type_expr, key_expr, func.count()).group_by(
        type_expr, key_expr).all()

    counts: Dict[str, int] = {}
    for json_type, value, count in rows:
        key = _python_group_key(json_type, value)
        if key is None:
            return None  # an object- or array-valued group; let Python decide
        counts[key] = counts.get(key, 0) + int(count)
    return counts


def refresh_facet_counts(db: Session, *, object_type_id: str, field: str,
                         project_id: Optional[str] = None) -> Dict[str, Any]:
    """Recompute and store the facet counts for one property.

    This pays the aggregate so that reads do not. On the ten-million-object
    reference fixture, grouping `category` cost **2.724 s** through
    `POST /object-sets/facets/refresh`, against a **9.235 ms** read from the
    stored counts and 2,713.288 ms computing it exactly. Run it on a schedule,
    or after a load, at whatever staleness the deployment will show.

    An earlier version of this docstring cited 56,487.9 ms here. That figure
    comes from `measure_read_path_bounds.py`, which times a different shape, and
    it does not describe what this function costs. Left corrected rather than
    deleted: a cost written into a docstring is what an operator sizes a refresh
    schedule against.

    Nothing called this until 2026-08-09. The table shipped at migration 0040
    and `aggregate_object_set` read from it whenever it was populated, but no
    route, job or load hook ever wrote to it, so every deployment computed every
    facet exactly and the stored path was unreachable in practice.

    Returns the counts it stored, so a caller can refresh and render in one go.
    """
    query, residual, _ = _prepared_object_query(
        db, object_type_id=object_type_id, project_id=project_id, filters=None)
    if residual:  # unreachable with filters=None; guards a future caller
        raise ValueError("facet rollups are computed over the unfiltered type")
    counts = _sql_group_counts(db, query, field)
    if counts is None:
        # A group key SQL cannot render the way Python does. Falling back to the
        # streaming pass here would store numbers the exact path disagrees with,
        # so nothing is stored and reads keep computing exactly.
        raise ValueError(f"'{field}' cannot be grouped in SQL for this object type")

    scope = project_id or "default"
    computed_at = int(time.time())
    db.query(models.ObjectFacetCount).filter(
        models.ObjectFacetCount.object_type_id == object_type_id,
        models.ObjectFacetCount.field == field,
        models.ObjectFacetCount.project_id == scope,
    ).delete(synchronize_session=False)
    for group_key, count in counts.items():
        db.add(models.ObjectFacetCount(
            id=f"facet_{uuid.uuid4().hex}", project_id=scope,
            object_type_id=object_type_id, field=field,
            group_key=group_key, count=count, computed_at=computed_at,
        ))
    db.commit()
    return {
        "object_type_id": object_type_id, "field": field,
        "project_id": scope, "computed_at": computed_at,
        "groups": [{"group": key, "count": counts[key]} for key in sorted(counts)],
    }


def _read_facet_rollup(db: Session, object_type_id: str, field: Optional[str],
                       project_id: Optional[str], max_age_seconds: Optional[int]):
    """Stored counts for this facet, or None when they cannot be used.

    Returns None -- meaning "compute it exactly" -- when no rollup exists or it
    is older than the caller will accept. A rollup is never used for a filtered
    aggregate, because it describes the whole type.
    """
    if field is None:
        return None
    rows = db.query(models.ObjectFacetCount).filter(
        models.ObjectFacetCount.object_type_id == object_type_id,
        models.ObjectFacetCount.field == field,
        models.ObjectFacetCount.project_id == (project_id or "default"),
    ).all()
    if not rows:
        return None
    computed_at = min(row.computed_at for row in rows)
    if max_age_seconds is not None and int(time.time()) - computed_at > max_age_seconds:
        return None
    return computed_at, {row.group_key: row.count for row in rows}


def aggregate_object_set(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
    group_by: Optional[str] = None,
    metrics: Optional[List[Dict[str, Any]]] = None,
    max_rollup_age_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    requested_metrics = [metric for metric in (metrics or []) if isinstance(metric, dict)]

    if not requested_metrics and not filters:
        # Stored counts, when there are any and the caller accepts their age.
        # Only for an unfiltered aggregate: a rollup describes the whole type.
        rollup = _read_facet_rollup(
            db, object_type_id, group_by, project_id, max_rollup_age_seconds)
        if rollup is not None:
            computed_at, counts = rollup
            return {
                "object_type_id": object_type_id,
                "filters": {},
                "group_by": group_by,
                "total": sum(counts.values()),
                "groups": [{"group": key, "count": counts[key]} for key in sorted(counts)],
                # Never omitted. A caller that does not look still has it in the
                # payload, which is the difference between stale and misleading.
                "source": "rollup",
                "computed_at": computed_at,
            }

    if not requested_metrics:
        query, residual, _ = _prepared_object_query(
            db, object_type_id=object_type_id, project_id=project_id, filters=filters)
        if not residual:
            counts = _sql_group_counts(db, query, group_by)
            if counts is not None:
                return {
                    "object_type_id": object_type_id,
                    "filters": filters or {},
                    "group_by": group_by,
                    "total": sum(counts.values()),
                    "groups": [{"group": key, "count": counts[key]} for key in sorted(counts)],
                    "source": "exact",
                }

    # Accumulators per group rather than the rows themselves. The previous
    # version kept every row of the object type in `grouped` purely to call
    # len() on the lists and re-read a few fields, so a facet count over ten
    # million objects held ten million ORM instances to produce twenty numbers.
    counts: Dict[str, int] = {}
    tallies: Dict[str, Dict[str, Dict[str, Any]]] = {}
    total = 0

    rows = iter_object_rows(
        db, object_type_id=object_type_id, project_id=project_id, filters=filters)
    for row in rows:
        record = _object_to_dict(row, include_lineage=True)
        raw_key = _record_value(record, group_by) if group_by else "all"
        key = str(raw_key if raw_key is not None else "null")
        counts[key] = counts.get(key, 0) + 1
        total += 1
        if requested_metrics:
            group_tallies = tallies.setdefault(key, {})
            for metric in requested_metrics:
                field = metric.get("field")
                alias = (metric.get("alias")
                         or f"{str(metric.get('operation', 'count')).lower()}_{field or 'rows'}")
                tally = group_tallies.setdefault(
                    alias, {"present": 0, "n": 0, "sum": 0.0, "min": None, "max": None})
                if not field:
                    continue
                value = _record_value(record, field)
                if value is not None:
                    tally["present"] += 1
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    number = float(value)
                    tally["n"] += 1
                    tally["sum"] += number
                    tally["min"] = number if tally["min"] is None else min(tally["min"], number)
                    tally["max"] = number if tally["max"] is None else max(tally["max"], number)

    groups: List[Dict[str, Any]] = []
    for key in sorted(counts):
        aggregate: Dict[str, Any] = {"group": key, "count": counts[key]}
        for metric in requested_metrics:
            field = metric.get("field")
            operation = str(metric.get("operation", "count")).lower()
            alias = metric.get("alias") or f"{operation}_{field or 'rows'}"
            tally = tallies.get(key, {}).get(
                alias, {"present": 0, "n": 0, "sum": 0.0, "min": None, "max": None})
            if operation == "count":
                aggregate[alias] = tally["present"] if field else counts[key]
            elif operation == "sum":
                aggregate[alias] = tally["sum"]
            elif operation == "avg":
                aggregate[alias] = tally["sum"] / tally["n"] if tally["n"] else None
            elif operation == "min":
                aggregate[alias] = tally["min"]
            elif operation == "max":
                aggregate[alias] = tally["max"]
        groups.append(aggregate)

    return {
        "object_type_id": object_type_id,
        "filters": filters or {},
        "group_by": group_by,
        "total": total,
        "groups": groups,
        "source": "exact",
    }


def _id_chunks(ids: Iterable[str], size: int = 500) -> Iterable[List[str]]:
    """Ids in sorted batches small enough for one IN list on any backend."""
    ordered = sorted(ids)
    for start in range(0, len(ordered), size):
        yield ordered[start:start + size]


def search_around_objects(
    db: Session,
    *,
    object_ids: List[str],
    project_id: Optional[str] = None,
    link_type_id: Optional[str] = None,
    direction: str = "both",
    target_object_type_id: Optional[str] = None,
    depth: int = 1,
) -> Dict[str, Any]:
    direction = direction.lower()
    if direction not in {"incoming", "outgoing", "both"}:
        raise ValueError("direction must be incoming, outgoing, or both")
    link_type_query = db.query(models.LinkType).filter(models.LinkType.id == link_type_id) if link_type_id else None
    if link_type_query is not None and project_id is not None:
        link_type_query = link_type_query.filter(models.LinkType.project_id == project_id)
    if link_type_id and not link_type_query.first():
        raise ValueError(f"LinkType '{link_type_id}' not found")
    target_query = db.query(models.ObjectType).filter(models.ObjectType.id == target_object_type_id) if target_object_type_id else None
    if target_query is not None and project_id is not None:
        target_query = target_query.filter(models.ObjectType.project_id == project_id)
    if target_object_type_id and not target_query.first():
        raise ValueError(f"ObjectType '{target_object_type_id}' not found")

    bounded_depth = max(1, min(int(depth), 6))
    seed_ids = [str(object_id) for object_id in object_ids]
    frontier: Set[str] = set(seed_ids)
    visited: Set[str] = set(seed_ids)
    node_ids: Set[str] = set(seed_ids)
    edge_ids: Set[str] = set()

    # Each hop reads only the links that touch the frontier, as three columns, and looks
    # its neighbours up in one batch. It used to read every link of the project per hop
    # and then look each neighbour up with a query of its own.
    for _ in range(bounded_depth):
        if not frontier:
            break
        next_frontier: Set[str] = set()
        links: Dict[str, Tuple[str, str]] = {}
        for chunk in _id_chunks(frontier):
            ends = []
            if direction in {"outgoing", "both"}:
                ends.append(models.LinkInstance.source_object_id.in_(chunk))
            if direction in {"incoming", "both"}:
                ends.append(models.LinkInstance.target_object_id.in_(chunk))
            query = db.query(models.LinkInstance.id, models.LinkInstance.source_object_id,
                             models.LinkInstance.target_object_id).filter(or_(*ends))
            if project_id is not None:
                query = query.filter(models.LinkInstance.project_id == project_id)
            if link_type_id:
                query = query.filter(models.LinkInstance.link_type_id == link_type_id)
            for link_id, source_id, target_id in query:
                links[link_id] = (source_id, target_id)
        hops: List[Tuple[str, str, str, str]] = []
        for link_id, (source_id, target_id) in links.items():
            if direction in {"outgoing", "both"} and source_id in frontier:
                hops.append((link_id, source_id, target_id, target_id))
            if direction in {"incoming", "both"} and target_id in frontier:
                hops.append((link_id, source_id, target_id, source_id))
        neighbour_types: Dict[str, str] = {}
        for chunk in _id_chunks({neighbor_id for *_, neighbor_id in hops}):
            query = db.query(models.ObjectInstance.id, models.ObjectInstance.object_type_id).filter(
                models.ObjectInstance.id.in_(chunk))
            if project_id is not None:
                query = query.filter(models.ObjectInstance.project_id == project_id)
            neighbour_types.update(dict(query.all()))
        for link_id, source_id, target_id, neighbor_id in hops:
            if neighbor_id not in neighbour_types:
                continue
            if target_object_type_id and neighbour_types[neighbor_id] != target_object_type_id:
                continue
            edge_ids.add(link_id)
            node_ids.add(source_id)
            node_ids.add(target_id)
            if neighbor_id not in visited:
                next_frontier.add(neighbor_id)
        visited.update(next_frontier)
        frontier = next_frontier

    nodes = [
        _object_to_dict(row, include_lineage=True)
        for row in db.query(models.ObjectInstance).filter(
            models.ObjectInstance.id.in_(node_ids),
            *([models.ObjectInstance.project_id == project_id] if project_id is not None else []),
        ).all()
    ] if node_ids else []
    edges = [
        _link_to_dict(row)
        for row in db.query(models.LinkInstance).filter(
            models.LinkInstance.id.in_(edge_ids),
            *([models.LinkInstance.project_id == project_id] if project_id is not None else []),
        ).all()
    ] if edge_ids else []

    return {
        "seed_object_ids": seed_ids,
        "depth": bounded_depth,
        "direction": direction,
        "nodes": nodes,
        "edges": edges,
    }


def spatial_query_objects(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
    geometry_field: str = "geometry",
    near: Optional[Dict[str, Any]] = None,
    radius_meters: Optional[float] = None,
    bbox: Optional[List[float]] = None,
    polygon: Optional[Dict[str, Any]] = None,
    limit: int = 100,
    include_lineage: bool = True,
    count_within: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    bounded_limit = max(0, min(int(limit), 10000))
    # A polygon to count matches inside of without filtering by it: a geofence lists the
    # kept objects inside and outside, and counts every object inside, past the limit too.
    within = normalize_geometry(count_within) if count_within else None
    near_point = geometry_reference_point(normalize_geometry(near) or {}) if near else None
    normalized_polygon = normalize_geometry(polygon) if polygon else None
    normalized_bbox = [float(item) for item in bbox] if bbox else None
    if normalized_bbox and len(normalized_bbox) != 4:
        raise ValueError("bbox must be [west, south, east, north]")
    if polygon and (not normalized_polygon or normalized_polygon.get("type") != "Polygon"):
        raise ValueError("polygon must be a GeoJSON Polygon")

    # Narrow to a bounding box in SQL before any geometry reaches Python. Without
    # this the spatial query is the one shape streaming made slower, because it
    # cannot stop early and every row pays the cost of an ORM instance, a
    # geometry extraction and a haversine before being rejected.
    #
    # The box is derived from whichever predicate was given -- an explicit bbox,
    # a polygon's own extent, or the square enclosing a radius -- and each is a
    # superset of the eventual answer, so the Python pass below still decides.
    prefilter_bounds = normalized_bbox
    if prefilter_bounds is None and normalized_polygon:
        prefilter_bounds = geometry_bbox(normalized_polygon)
    if prefilter_bounds is None and near_point and radius_meters is not None:
        prefilter_bounds = _radius_bounds(near_point, float(radius_meters))

    query, residual, _ = _prepared_object_query(
        db, object_type_id=object_type_id, project_id=project_id, filters=filters)
    # Prefer the materialized extent, which is indexable. The expression
    # pre-filter is the fallback for a query naming a non-default geometry
    # field, where the stored bounds describe something else.
    spatial_condition = None
    if prefilter_bounds and _geo_bounds_complete(db, object_type_id):
        spatial_condition = _materialized_bbox_condition(
            db, geometry_field, prefilter_bounds)
    if spatial_condition is None:
        spatial_condition = _bbox_prefilter(db, geometry_field, prefilter_bounds)
    if spatial_condition is not None:
        query = query.filter(spatial_condition)
    rows = _stream_object_rows(db, query, residual)

    # Only the page is retained. Previously every match became a full payload
    # dict, the whole list was sorted, and the first `limit` were returned: a
    # radius query returning fifty pins held every matching object first.
    #
    # `heapq.nlargest` semantics by hand: the heap keeps the `limit` smallest
    # distances, so the root is the worst kept candidate and is evicted when a
    # closer one arrives. The sequence number is part of the key so ties resolve
    # by scan order, which is what the previous stable sort did.
    kept: List[Tuple[float, int, Dict[str, Any]]] = []
    total = 0
    total_within = 0
    sequence = 0

    for row in rows:
        geometry = extract_geometry(row.properties or {}, geometry_field)
        if not geometry:
            continue

        ref_point = geometry_reference_point(geometry)
        geom_bbox = geometry_bbox(geometry)
        if normalized_bbox and (not geom_bbox or not _bbox_intersects(geom_bbox, normalized_bbox)):
            continue
        if normalized_polygon and (not ref_point or not point_in_polygon(ref_point, normalized_polygon)):
            continue

        distance = None
        if near_point:
            if not ref_point:
                continue
            distance = haversine_distance_meters(near_point, ref_point)
            if radius_meters is not None and distance > float(radius_meters):
                continue

        total += 1
        if within and ref_point and point_in_polygon(ref_point, within):
            total_within += 1
        sequence += 1
        rank = distance if near_point else float(sequence)
        if not bounded_limit:
            continue
        if len(kept) == bounded_limit and rank >= -kept[0][0]:
            continue

        payload = _object_to_dict(row, include_lineage=include_lineage)
        mgrs = encode_mgrs(ref_point[1], ref_point[0])["mgrs"] if ref_point else None
        payload["geometry"] = geometry
        payload["spatial"] = {
            "bbox": geom_bbox,
            "reference_point": {"longitude": ref_point[0], "latitude": ref_point[1]} if ref_point else None,
            "distance_meters": round(distance, 3) if distance is not None else None,
            "mgrs": mgrs,
        }
        heapq.heappush(kept, (-rank, -sequence, payload))
        if len(kept) > bounded_limit:
            heapq.heappop(kept)

    objects = [payload for _, _, payload in sorted(kept, key=lambda item: (-item[0], -item[1]))]

    return {
        "object_type_id": object_type_id,
        "filters": filters or {},
        "geometry_field": geometry_field,
        "query": {
            "near": near,
            "radius_meters": radius_meters,
            "bbox": bbox,
            "polygon": polygon,
        },
        "total": total,
        **({"total_within": total_within} if within else {}),
        "count": len(objects),
        "objects": objects,
    }


def object_to_geojson_feature(obj: Dict[str, Any], *, geometry_field: str = "geometry", include_properties: bool = True) -> Optional[Dict[str, Any]]:
    geometry = obj.get("geometry") or extract_geometry(obj.get("properties") or {}, geometry_field)
    if not geometry:
        return None

    properties = {
        "object_id": obj["id"],
        "object_type_id": obj["object_type_id"],
        "source_asset_id": obj.get("source_asset_id"),
    }
    if include_properties:
        object_properties = dict(obj.get("properties") or {})
        object_properties.pop(geometry_field, None)
        object_properties.pop("geometry", None)
        properties.update(object_properties)
    if obj.get("spatial"):
        properties["spatial"] = obj["spatial"]

    return {
        "type": "Feature",
        "id": obj["id"],
        "geometry": geometry,
        "properties": properties,
    }


def object_set_feature_collection(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    filters: Optional[Any] = None,
    geometry_field: str = "geometry",
    limit: int = 1000,
    include_properties: bool = True,
) -> Dict[str, Any]:
    query = spatial_query_objects(
        db,
        object_type_id=object_type_id,
        project_id=project_id,
        filters=filters,
        geometry_field=geometry_field,
        limit=limit,
        include_lineage=False,
    )
    features = [
        feature for feature in (
            object_to_geojson_feature(obj, geometry_field=geometry_field, include_properties=include_properties)
            for obj in query["objects"]
        )
        if feature
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {
            "object_type_id": object_type_id,
            "filters": filters or {},
            "geometry_field": geometry_field,
            "feature_count": len(features),
            # Every matching object with geometry, where `feature_count` is those returned.
            # The query counted it and this dropped it, so a map of 2,000 read as the layer.
            "total": query["total"],
        },
    }


def evaluate_saved_object_set(
    db: Session,
    *,
    saved_object_set: models.SavedObjectSet,
    limit: int = 100,
    include_lineage: bool = True,
) -> Dict[str, Any]:
    return query_object_set(
        db,
        object_type_id=saved_object_set.object_type_id,
        project_id=saved_object_set.project_id,
        filters=saved_object_set.filters or {},
        limit=limit,
        include_lineage=include_lineage,
    )


def render_map_layer(
    db: Session,
    *,
    layer: models.MapLayerDefinition,
    limit: int = 1000,
) -> Dict[str, Any]:
    filters = layer.filters or {}
    object_type_id = layer.object_type_id
    if layer.saved_object_set_id:
        saved = db.query(models.SavedObjectSet).filter(
            models.SavedObjectSet.id == layer.saved_object_set_id,
            models.SavedObjectSet.project_id == layer.project_id,
        ).first()
        if not saved:
            raise ValueError(f"SavedObjectSet '{layer.saved_object_set_id}' not found")
        object_type_id = saved.object_type_id
        filters = {**(saved.filters or {}), **filters}

    collection = object_set_feature_collection(
        db,
        object_type_id=object_type_id,
        project_id=layer.project_id,
        filters=filters,
        geometry_field=layer.geometry_field,
        limit=limit,
        include_properties=True,
    )
    collection["layer"] = {
        "id": layer.id,
        "display_name": layer.display_name,
        "description": layer.description,
        "object_type_id": object_type_id,
        "saved_object_set_id": layer.saved_object_set_id,
        "geometry_field": layer.geometry_field,
        "filters": filters,
        "style": layer.style or {},
        "visible": layer.visible,
        "owner": layer.owner,
    }
    collection["metadata"]["layer_id"] = layer.id
    collection["metadata"]["style"] = layer.style or {}
    return collection


def build_object_profile(
    db: Session,
    *,
    object_type_id: str,
    object_id: str,
    project_id: Optional[str] = None,
    linked_limit: int = 50,
) -> Dict[str, Any]:
    obj = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.id == object_id,
        models.ObjectInstance.object_type_id == object_type_id,
        *([models.ObjectInstance.project_id == project_id] if project_id is not None else []),
    ).first()
    if not obj:
        raise ValueError(f"ObjectInstance '{object_id}' not found")
    object_type = db.query(models.ObjectType).filter(
        models.ObjectType.id == object_type_id,
        *([models.ObjectType.project_id == project_id] if project_id is not None else []),
    ).first()
    if not object_type:
        raise ValueError(f"ObjectType '{object_type_id}' not found")

    project_filters = [models.LinkInstance.project_id == project_id] if project_id is not None else []
    outbound_links = db.query(models.LinkInstance).filter(models.LinkInstance.source_object_id == object_id, *project_filters).all()
    inbound_links = db.query(models.LinkInstance).filter(models.LinkInstance.target_object_id == object_id, *project_filters).all()
    neighbor_ids = [link.target_object_id for link in outbound_links] + [link.source_object_id for link in inbound_links]
    linked_objects = [
        _object_to_dict(row, include_lineage=True)
        for row in db.query(models.ObjectInstance).filter(
            models.ObjectInstance.id.in_(neighbor_ids),
            *([models.ObjectInstance.project_id == project_id] if project_id is not None else []),
        ).limit(linked_limit).all()
    ] if neighbor_ids else []

    geometry = extract_geometry(obj.properties or {})
    spatial = None
    if geometry:
        ref_point = geometry_reference_point(geometry)
        spatial = {
            "geometry": geometry,
            "bbox": geometry_bbox(geometry),
            "reference_point": {"longitude": ref_point[0], "latitude": ref_point[1]} if ref_point else None,
            "mgrs": encode_mgrs(ref_point[1], ref_point[0])["mgrs"] if ref_point else None,
        }

    return {
        "object": {**_object_to_dict(obj, include_lineage=True), "spatial": spatial},
        "object_type": {
            "id": object_type.id,
            "display_name": object_type.display_name,
            "description": object_type.description,
            "properties": object_type.properties,
        },
        "inbound_links": [_link_to_dict(link) for link in inbound_links],
        "outbound_links": [_link_to_dict(link) for link in outbound_links],
        "linked_objects": linked_objects,
        "metrics": {
            "inbound_link_count": len(inbound_links),
            "outbound_link_count": len(outbound_links),
            "linked_object_count": len(linked_objects),
            "has_geometry": bool(geometry),
        },
    }


def evaluate_geofence(
    db: Session,
    *,
    object_type_id: str,
    project_id: Optional[str] = None,
    geofence: Optional[Dict[str, Any]] = None,
    bbox: Optional[List[float]] = None,
    filters: Optional[Any] = None,
    geometry_field: str = "geometry",
    limit: int = 1000,
) -> Dict[str, Any]:
    if geofence:
        polygon = normalize_geometry(geofence)
        if not polygon or polygon.get("type") != "Polygon":
            raise ValueError("geofence must be a GeoJSON Polygon")
    elif bbox:
        if len(bbox) != 4:
            raise ValueError("bbox must be [west, south, east, north]")
        polygon = bbox_to_polygon(bbox)
    else:
        raise ValueError("geofence or bbox is required")

    query = spatial_query_objects(
        db,
        object_type_id=object_type_id,
        project_id=project_id,
        filters=filters,
        geometry_field=geometry_field,
        limit=limit,
        include_lineage=False,
        count_within=polygon,
    )
    inside: List[Dict[str, Any]] = []
    outside: List[Dict[str, Any]] = []
    for obj in query["objects"]:
        reference_point = (obj.get("spatial") or {}).get("reference_point")
        if not reference_point:
            outside.append(obj)
            continue
        point = (reference_point["longitude"], reference_point["latitude"])
        if point_in_polygon(point, polygon):
            inside.append(obj)
        else:
            outside.append(obj)

    return {
        "object_type_id": object_type_id,
        "geometry_field": geometry_field,
        "geofence": polygon,
        # Over every object, not the `limit` kept: classifying only the kept objects missed
        # every object inside the fence past them, and the ops event took its severity
        # from that count. The lists stay the kept objects.
        "summary": {
            "total": query["total"],
            "inside": query["total_within"],
            "outside": query["total"] - query["total_within"],
        },
        "inside": inside,
        "outside": outside,
    }


def validate_link_instance_candidate(
    db: Session,
    *,
    link_type: models.LinkType,
    source: models.ObjectInstance,
    target: models.ObjectInstance,
    exclude_link_id: Optional[str] = None,
    holders: Optional[Dict[str, Dict[str, set]]] = None,
    ancestry: Optional[type_hierarchy.Ancestry] = None,
) -> List[str]:
    """`holders`, when given, is `link_end_holders` for the batch the caller is checking, and
    `ancestry` the batch's `type_hierarchy.Ancestry`, so a batch reads the hierarchy once.

    An end takes an object of the end's type or of a type below it in the link type's project
    (F2); an exact match reads nothing."""
    if ancestry is None:
        ancestry = type_hierarchy.Ancestry(db, link_type.project_id)
    errors: List[str] = type_hierarchy.link_end_errors(ancestry, link_type, source, target)

    cardinality = (link_type.cardinality or "MANY_TO_MANY").upper()

    def _taken(end_column, object_id: str) -> bool:
        if holders is not None:
            # The caller read, for a batch, which links of this type hold each end.
            return bool(holders[end_column.key].get(object_id, set()) - {exclude_link_id})
        # Ask SQL whether one link of this type already holds this end, rather than loading
        # every link of the type on each create.
        query = db.query(models.LinkInstance.id).filter(
            models.LinkInstance.link_type_id == link_type.id,
            models.LinkInstance.project_id == link_type.project_id,
            end_column == object_id,
        )
        if exclude_link_id:
            query = query.filter(models.LinkInstance.id != exclude_link_id)
        return query.first() is not None

    if cardinality in {"ONE_TO_ONE", "MANY_TO_ONE"} and _taken(models.LinkInstance.source_object_id, source.id):
        errors.append(f"Cardinality {cardinality} allows at most one target for source '{source.id}'")
    if cardinality in {"ONE_TO_ONE", "ONE_TO_MANY"} and _taken(models.LinkInstance.target_object_id, target.id):
        errors.append(f"Cardinality {cardinality} allows at most one source for target '{target.id}'")
    return errors


def link_end_holders(db: Session, link_type: models.LinkType, source_ids, target_ids) -> Dict[str, Dict[str, set]]:
    """For a batch of candidate links of one type: which persisted links of that type hold each
    source and each target end, read 500 ids a query. Only the ends the type's cardinality
    restricts are read. Answers what `validate_link_instance_candidate` asks per end."""
    cardinality = (link_type.cardinality or "MANY_TO_MANY").upper()
    holders: Dict[str, Dict[str, set]] = {"source_object_id": {}, "target_object_id": {}}
    ends = []
    if cardinality in {"ONE_TO_ONE", "MANY_TO_ONE"}:
        ends.append((models.LinkInstance.source_object_id, source_ids))
    if cardinality in {"ONE_TO_ONE", "ONE_TO_MANY"}:
        ends.append((models.LinkInstance.target_object_id, target_ids))
    for end_column, ids in ends:
        keys = sorted({str(value) for value in ids if value})
        found = holders[end_column.key]
        for start in range(0, len(keys), 500):
            for link_id, end_id in db.query(models.LinkInstance.id, end_column).filter(
                models.LinkInstance.link_type_id == link_type.id,
                models.LinkInstance.project_id == link_type.project_id,
                end_column.in_(keys[start:start + 500]),
            ):
                found.setdefault(end_id, set()).add(link_id)
    return holders


def resolve_value(expression: Any, source: Dict[str, Any]) -> Any:
    if isinstance(expression, str) and expression.startswith("$"):
        return source.get(expression[1:])
    if isinstance(expression, dict):
        if "from" in expression:
            return source.get(expression["from"])
        if "value" in expression:
            return expression["value"]
        if "template" in expression:
            return templating.fill(expression["template"], source)
    return expression


def stable_object_id(object_type_id: str, record: Dict[str, Any]) -> str:
    encoded = json.dumps(record, sort_keys=True, default=str)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return f"{object_type_id}:{digest}"


def _filter_records(records: List[Dict[str, Any]], step: Dict[str, Any]) -> List[Dict[str, Any]]:
    field = step.get("field")
    if not field:
        return records

    if "equals" in step:
        return [record for record in records if record.get(field) == step["equals"]]
    if "not_equals" in step:
        return [record for record in records if record.get(field) != step["not_equals"]]
    if "contains" in step:
        needle = str(step["contains"]).lower()
        return [record for record in records if needle in str(record.get(field, "")).lower()]
    if "exists" in step:
        exists = bool(step["exists"])
        return [record for record in records if (field in record and record[field] is not None) == exists]
    return records


def _project_records(records: List[Dict[str, Any]], fields: Iterable[str]) -> List[Dict[str, Any]]:
    field_set = list(fields)
    return [{field: record.get(field) for field in field_set if field in record} for record in records]


def _normalize_records(records: List[Dict[str, Any]], fields: Iterable[str]) -> List[Dict[str, Any]]:
    normalized = []
    for record in records:
        next_record = dict(record)
        for field in fields:
            if isinstance(next_record.get(field), str):
                next_record[field] = re.sub(r"\s+", " ", next_record[field].strip())
        normalized.append(next_record)
    return normalized


def _classify_records(records: List[Dict[str, Any]], step: Dict[str, Any]) -> List[Dict[str, Any]]:
    field = step.get("field")
    target_field = step.get("target_field", f"{field}_class")
    labels = step.get("labels", {})
    default_label = step.get("default", "unclassified")

    classified = []
    for record in records:
        text = str(record.get(field, "")).lower()
        label = default_label
        for candidate, keywords in labels.items():
            if any(str(keyword).lower() in text for keyword in keywords):
                label = candidate
                break
        next_record = dict(record)
        next_record[target_field] = label
        classified.append(next_record)
    return classified


def _summarize_records(records: List[Dict[str, Any]], step: Dict[str, Any]) -> List[Dict[str, Any]]:
    field = step.get("field")
    target_field = step.get("target_field", f"{field}_summary")
    max_chars = int(step.get("max_chars", 160))

    summarized = []
    for record in records:
        text = str(record.get(field, ""))
        summary = text[:max_chars].strip()
        if len(text) > max_chars:
            summary = f"{summary}..."
        next_record = dict(record)
        next_record[target_field] = summary
        summarized.append(next_record)
    return summarized


def _derive_geo_points(records: List[Dict[str, Any]], step: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    target_field = step.get("target_field", "geometry")
    longitude_field = step.get("longitude_field", "longitude")
    latitude_field = step.get("latitude_field", "latitude")
    longitude_expr = step.get("longitude")
    latitude_expr = step.get("latitude")
    created = 0
    skipped = 0
    output = []

    for record in records:
        longitude = resolve_value(longitude_expr, record) if longitude_expr is not None else record.get(longitude_field)
        latitude = resolve_value(latitude_expr, record) if latitude_expr is not None else record.get(latitude_field)
        geometry = make_geo_point(longitude, latitude)
        next_record = dict(record)
        if geometry:
            next_record[target_field] = geometry
            created += 1
        else:
            skipped += 1
            if step.get("strict"):
                raise ValueError(f"derive_geo_point could not build geometry for record '{record.get('id')}'")
        output.append(next_record)

    return output, {"geometries_created": created, "geometries_skipped": skipped}


def _derive_mgrs(records: List[Dict[str, Any]], step: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    geometry_field = step.get("geometry_field", "geometry")
    target_field = step.get("target_field", "mgrs")
    precision = int(step.get("precision", 5))
    created = 0
    skipped = 0
    output = []

    for record in records:
        geometry = normalize_geometry(record.get(geometry_field))
        ref_point = geometry_reference_point(geometry or {}) if geometry else None
        next_record = dict(record)
        if ref_point:
            next_record[target_field] = encode_mgrs(ref_point[1], ref_point[0], precision=precision)["mgrs"]
            created += 1
        else:
            skipped += 1
            if step.get("strict"):
                raise ValueError(f"derive_mgrs could not resolve geometry for record '{record.get('id')}'")
        output.append(next_record)

    return output, {"mgrs_created": created, "mgrs_skipped": skipped}


def hydrate_objects(
    db: Session,
    records: List[Dict[str, Any]],
    step: Dict[str, Any],
    *,
    pipeline_id: str,
    run_id: str,
    source_asset_id: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    object_type_id = step["object_type_id"]
    object_type = db.query(models.ObjectType).filter(models.ObjectType.id == object_type_id).first()
    if not object_type:
        raise ValueError(f"ObjectType '{object_type_id}' not found")

    object_id_field = step.get("object_id_field")
    object_id_expr = step.get("object_id")
    property_map = step.get("property_map") or {}
    upsert = bool(step.get("upsert", True))
    # The field holding the IRI a record was read from (`_iri` in what `rdf-records` writes).
    # An object's id is its IRI's last segment, so two IRIs can give one id: the IRI is kept
    # in the object's lineage, and a record from another IRI is refused rather than written
    # over it (decision D8).
    iri_field = step.get("iri_field")
    batch_iris: Dict[str, str] = {}
    hydrated_records: List[Dict[str, Any]] = []
    materialized = 0
    updated = 0
    from . import object_writes, ontology_runtime_v1

    def _object_id_for(record: Dict[str, Any]) -> Any:
        if object_id_expr is not None:
            return resolve_value(object_id_expr, record)
        if object_id_field:
            return record.get(object_id_field)
        return stable_object_id(object_type_id, record)

    # Two per-record statements removed before the loop starts, both measured by
    # oms/measure_object_write_cost.py. The schema is a per-type fact, so it is
    # resolved once; the persisted change-event version is a per-object fact, so
    # it is read for the whole batch in one grouped query rather than one max()
    # per object -- the last per-object read a6a4218 left on this path.
    resolve_schema = object_writes.schema_resolver(db)
    candidate_ids = [str(candidate) for candidate in (_object_id_for(record) for record in records)
                     if candidate]
    ontology_runtime_v1.prime_change_versions(db, object_type.project_id, candidate_ids)
    try:
        from . import decision_intelligence

        decision_intelligence.prime_snapshot_seqs(db, object_type.project_id, object_type_id, candidate_ids)
    except Exception:
        # The snapshot is a read model, recorded best-effort per object; priming it
        # must not fail a hydrate the recorder itself would not have failed.
        pass
    # The objects that already exist, read for the batch in chunks rather than one
    # select per record: the suite census measured that select at x1000 on a hydrate
    # of 1,000 records. Objects created by this loop are deliberately not added, so a
    # record repeating an id behaves exactly as it did when each record asked alone.
    unique_ids = sorted(set(candidate_ids))
    existing_by_id: Dict[str, models.ObjectInstance] = {}
    for start in range(0, len(unique_ids), 500):
        for row in db.query(models.ObjectInstance).filter(
                models.ObjectInstance.id.in_(unique_ids[start:start + 500])).all():
            existing_by_id[row.id] = row

    # Superseded valid-time intervals are closed for the whole hydrate at once
    # (DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE section 2).
    with ontology_runtime_v1.batched_interval_closes(db):
        for record in records:
            object_id = _object_id_for(record)
            if not object_id:
                raise ValueError("map_to_ontology step could not resolve object id")

            properties = {
                target: resolve_value(source_expr, record)
                for target, source_expr in property_map.items()
            } if property_map else dict(record)
            if step.get("omit_nulls"):
                properties = {key: value for key, value in properties.items() if value is not None}

            # Checked here rather than left to the chokepoint so the contract this
            # function has always had survives: pipeline execution catches ValueError,
            # and a 422 raised from inside the write would pass straight through it.
            errors = validate_object_properties(object_type, properties,
                                                schema=resolve_schema(object_type))
            if errors:
                raise ValueError("; ".join(errors))

            existing = existing_by_id.get(str(object_id))
            lineage = {
                "source_asset_id": source_asset_id,
                "pipeline_id": pipeline_id,
                "pipeline_run_id": run_id,
                "operation": "map_to_ontology",
            }
            iri = record.get(iri_field) if iri_field else None
            if isinstance(iri, str) and iri:
                earlier = batch_iris.get(str(object_id))
                if earlier is None and existing is not None and existing.object_type_id == object_type_id:
                    recorded = (existing.lineage or {}).get("iri") if isinstance(existing.lineage, dict) else None
                    earlier = recorded if isinstance(recorded, str) and recorded else None
                if earlier and earlier != iri:
                    raise ValueError(f"ObjectInstance '{object_id}' came from <{earlier}>, and this record is <{iri}>: "
                                     "two IRIs with one last segment give one id, so load one of them under another "
                                     "id prefix")
                batch_iris[str(object_id)] = iri
                lineage["iri"] = iri
            if existing:
                if existing.project_id != object_type.project_id:
                    raise ValueError(f"ObjectInstance '{object_id}' belongs to another project; object ids are unique "
                                     "across projects, so prefix this project's ids (a namespace_id step, or id_prefix "
                                     "when converting RDF records)")
                # An object of another type holding the id was updated with this type's
                # properties, validated against this type's schema, and kept its own type.
                # Pipeline Builder rejects the same row as OBJECT_ID_CONFLICT.
                if existing.object_type_id != object_type_id:
                    recorded = (existing.lineage or {}).get("iri") if isinstance(existing.lineage, dict) else None
                    detail = (f" (it came from <{recorded}>, and this record is <{iri}>)"
                              if isinstance(recorded, str) and recorded and isinstance(iri, str) and iri and recorded != iri else "")
                    raise ValueError(f"ObjectInstance '{object_id}' belongs to another object type{detail}")
                if not upsert:
                    raise ValueError(f"ObjectInstance '{object_id}' already exists")
                existing.source_asset_id = source_asset_id
                object_writes.update_object(
                    db,
                    existing,
                    properties=properties,
                    schema=resolve_schema(object_type),
                    actor="pipeline",
                    event_type="pipeline.object.updated",
                    source_type="pipeline_run",
                    source_id=run_id,
                    lineage=lineage,
                    evidence={"pipeline_id": pipeline_id, "pipeline_run_id": run_id,
                              "source_asset_id": source_asset_id},
                )
                updated += 1
            else:
                object_writes.create_object(
                    db,
                    object_id=str(object_id),
                    object_type_id=object_type_id,
                    project_id=object_type.project_id,
                    properties=properties,
                    schema=resolve_schema(object_type),
                    source_asset_id=source_asset_id,
                    lineage=lineage,
                    actor="pipeline",
                    event_type="pipeline.object.created",
                    source_type="pipeline_run",
                    source_id=run_id,
                    evidence={"pipeline_id": pipeline_id, "pipeline_run_id": run_id,
                              "source_asset_id": source_asset_id},
                    object_type=object_type,
                )
                materialized += 1

            next_record = dict(record)
            next_record["_ontology_object_id"] = str(object_id)
            hydrated_records.append(next_record)

    return hydrated_records, {"materialized_objects": materialized, "updated_objects": updated}


def hydrate_links(
    db: Session,
    records: List[Dict[str, Any]],
    step: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    link_type_id = step["link_type_id"]
    link_type = db.query(models.LinkType).filter(models.LinkType.id == link_type_id).first()
    if not link_type:
        raise ValueError(f"LinkType '{link_type_id}' not found")

    source_field = step["source_object_id_field"]
    target_field = step["target_object_id_field"]
    property_map = step.get("property_map") or {}
    created = 0
    skipped = 0

    # The records' objects, which of their link ids already exist and which links hold each
    # restricted end are read for the batch, 500 ids a query, in place of up to five reads per
    # record. Links this step adds are not added to them, as the per-record reads, which could
    # not see unflushed rows, never saw them either.
    pairs = [(record.get(source_field), record.get(target_field)) for record in records]
    pairs = [(str(source_id), str(target_id)) for source_id, target_id in pairs if source_id and target_id]
    object_ids = sorted({object_id for pair in pairs for object_id in pair})
    objects_by_id: Dict[str, models.ObjectInstance] = {}
    for start in range(0, len(object_ids), 500):
        for row in db.query(models.ObjectInstance).filter(
                models.ObjectInstance.id.in_(object_ids[start:start + 500])).all():
            objects_by_id[row.id] = row
    candidate_link_ids = sorted({
        str(step.get("link_id") or f"{link_type_id}:{source_id}:{target_id}") for source_id, target_id in pairs
    })
    existing_link_ids: set = set()
    for start in range(0, len(candidate_link_ids), 500):
        existing_link_ids.update(link_id for (link_id,) in db.query(models.LinkInstance.id).filter(
            models.LinkInstance.id.in_(candidate_link_ids[start:start + 500])))
    holders = link_end_holders(
        db, link_type, [source_id for source_id, _ in pairs], [target_id for _, target_id in pairs],
    )
    # The types of the records' objects that are not the link type's ends exactly: their parents
    # are read once for the batch, level by level, so a subtype end costs no read per record (F2).
    ancestry = type_hierarchy.Ancestry(db, link_type.project_id)
    ancestry.load({row.object_type_id for row in objects_by_id.values()}
                  - {link_type.source_object_type_id, link_type.target_object_type_id})

    for record in records:
        source_id = record.get(source_field)
        target_id = record.get(target_field)
        if not source_id or not target_id:
            skipped += 1
            continue
        source = objects_by_id.get(str(source_id))
        target = objects_by_id.get(str(target_id))
        if not source or not target:
            skipped += 1
            continue
        if source.project_id != link_type.project_id or target.project_id != link_type.project_id:
            raise ValueError("Link hydration crosses a project boundary")
        link_id = str(step.get("link_id") or f"{link_type_id}:{source_id}:{target_id}")
        link_errors = validate_link_instance_candidate(
            db,
            link_type=link_type,
            source=source,
            target=target,
            exclude_link_id=link_id,
            holders=holders,
            ancestry=ancestry,
        )
        if link_errors:
            skipped += 1
            continue
        if link_id in existing_link_ids:
            continue
        properties = {
            target_prop: resolve_value(source_expr, record)
            for target_prop, source_expr in property_map.items()
        }
        db.add(models.LinkInstance(
            id=link_id,
            project_id=link_type.project_id,
            link_type_id=link_type_id,
            source_object_id=str(source_id),
            target_object_id=str(target_id),
            properties=properties,
            created_at=now_ts(),
        ))
        created += 1

    return records, {"materialized_links": created, "skipped_links": skipped}


def _aggregate_pipeline_records(records: List[Dict[str, Any]], step: Dict[str, Any]) -> List[Dict[str, Any]]:
    group_by = step.get("group_by", [])
    aggregations = step.get("aggregations", [])
    groups: Dict[Tuple, List[Dict[str, Any]]] = {}
    for record in records:
        key = tuple(record.get(g) for g in group_by)
        groups.setdefault(key, []).append(record)
    output: List[Dict[str, Any]] = []
    for key, rows in groups.items():
        row: Dict[str, Any] = {g: k for g, k in zip(group_by, key)}
        for agg in aggregations:
            op = agg.get("op", "count")
            field = agg.get("field")
            alias = agg.get("as", f"{op}_{field}" if field else "count")
            nums = [
                r.get(field) for r in rows
                if isinstance(r.get(field), (int, float)) and not isinstance(r.get(field), bool)
            ]
            if op == "count":
                row[alias] = len(rows)
            elif op == "sum":
                row[alias] = sum(nums)
            elif op == "avg":
                row[alias] = sum(nums) / len(nums) if nums else 0
            elif op == "min":
                row[alias] = min(nums) if nums else None
            elif op == "max":
                row[alias] = max(nums) if nums else None
            else:
                row[alias] = None
        output.append(row)
    return output


def _join_pipeline_records(left: List[Dict[str, Any]], right: List[Dict[str, Any]], step: Dict[str, Any]) -> List[Dict[str, Any]]:
    left_on = step.get("left_on") or step.get("on")
    right_on = step.get("right_on") or step.get("on")
    how = step.get("how", "inner")
    prefix = step.get("prefix", "")
    index: Dict[Any, Dict[str, Any]] = {}
    for r in right:
        index.setdefault(r.get(right_on), r)
    output: List[Dict[str, Any]] = []
    for row in left:
        match = index.get(row.get(left_on))
        if match:
            merged = dict(row)
            for k, v in match.items():
                if k == right_on:
                    continue
                merged[f"{prefix}{k}"] = v
            output.append(merged)
        elif how == "left":
            output.append(dict(row))
    return output


def _dedupe_pipeline_records(records: List[Dict[str, Any]], keys: List[str]) -> List[Dict[str, Any]]:
    seen: Set = set()
    output: List[Dict[str, Any]] = []
    for record in records:
        marker = tuple(record.get(k) for k in keys) if keys else json.dumps(record, sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            output.append(record)
    return output


def _cast_value(value: Any, to: str) -> Any:
    try:
        if to == "string":
            return None if value is None else str(value)
        if to in ("integer", "int", "long"):
            return int(value)
        if to in ("double", "float", "number"):
            return float(value)
        if to == "boolean":
            return value if isinstance(value, bool) else str(value).strip().lower() in {"true", "1", "yes"}
    except (ValueError, TypeError):
        return None
    return value


def _pipeline_sort_key(value: Any):
    is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
    return (value is None, not is_num, value if is_num else str(value))


def pipeline_step_reference_errors(db: Session, project_id: str, steps: Any) -> List[str]:
    """Steps that name a dataset, object type or link type in another project.

    A pipeline reads and writes inside its own project. Its join and union steps used to
    fetch the named dataset by id alone, so a pipeline could copy another project's
    records into its output; `map_to_ontology` and `link_objects` wrote objects and links
    into whichever project owned the named type. Pipeline Builder refused the same
    references with a 409; these did not. A reference that does not exist is left to the
    step itself, which reports it as before.
    """
    from . import semantic_scope

    errors: List[str] = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict):
            continue
        operation = step.get("operation") or step.get("type")
        if operation == "join":
            refs = [(models.DataAsset, step.get("right_asset_id"), "dataset")]
        elif operation == "union":
            refs = [(models.DataAsset, step.get("asset_id"), "dataset")]
        elif operation == "map_to_ontology":
            refs = [(models.ObjectType, step.get("object_type_id"), "object type")]
        elif operation == "link_objects":
            refs = [(models.LinkType, step.get("link_type_id"), "link type")]
        else:
            continue
        for model, resource_id, label in refs:
            if not resource_id:
                continue
            row = db.get(model, str(resource_id))
            if row is None:
                continue
            owner = semantic_scope.object_type_project(row) if model is models.ObjectType else row.project_id
            if owner != project_id:
                errors.append(f"Step {index} ({operation}) names a {label} in another project")
    return errors


# Every operation execute_pipeline_steps runs. The integrity check reads this same set,
# so a step the executor runs is never reported as unsupported, nor the reverse.
PIPELINE_OPERATIONS = frozenset({
    "filter", "project", "select", "derive", "namespace_id", "derive_geo_point", "derive_mgrs",
    "normalize", "classify", "summarize", "map_to_ontology", "link_objects", "join", "union",
    "dedupe", "distinct", "cast", "aggregate", "group_by", "rename", "sort", "limit",
})


def execute_pipeline_steps(
    db: Session,
    *,
    pipeline: models.PipelineDefinition,
    run_id: str,
    input_asset: models.DataAsset,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    # Checked before any step runs, so a refused pipeline writes nothing, and checked on
    # every run, since a pipeline saved before this check may still name one.
    reference_errors = pipeline_step_reference_errors(db, pipeline.project_id, pipeline.steps)
    if reference_errors:
        raise ValueError("; ".join(reference_errors))
    records = copy.deepcopy(input_asset.records or [])
    step_lineage: List[Dict[str, Any]] = []
    aggregate_metrics: Dict[str, Any] = {
        "steps": len(pipeline.steps or []),
        "materialized_objects": 0,
        "updated_objects": 0,
        "materialized_links": 0,
        "skipped_links": 0,
        "geometries_created": 0,
        "geometries_skipped": 0,
        "mgrs_created": 0,
        "mgrs_skipped": 0,
    }

    for index, step in enumerate(pipeline.steps or []):
        operation = step.get("operation") or step.get("type")
        if not operation:
            raise ValueError(f"Pipeline step {index} is missing an operation")

        records_in = len(records)
        metrics: Dict[str, Any] = {}

        if operation == "filter":
            records = _filter_records(records, step)
        elif operation in {"project", "select"}:
            records = _project_records(records, step.get("fields", []))
        elif operation == "derive":
            target_field = step["target_field"]
            records = [
                {**record, target_field: resolve_value(step.get("value"), record)}
                for record in records
            ]
        elif operation == "namespace_id":
            source_field = str(step.get("source_field") or "id")
            target_field = str(step.get("target_field") or "_ontology_id")
            prefix = str(step.get("prefix") or "")
            separator = str(step.get("separator") or ":")
            strict = bool(step.get("strict", True))
            namespaced = []
            for record in records:
                source_value = record.get(source_field)
                if source_value in {None, ""}:
                    if strict:
                        raise ValueError(f"namespace_id could not resolve field '{source_field}'")
                    namespaced.append(dict(record))
                    continue
                namespaced.append({**record, target_field: f"{prefix}{separator if prefix else ''}{source_value}"})
            records = namespaced
        elif operation == "derive_geo_point":
            records, metrics = _derive_geo_points(records, step)
        elif operation == "derive_mgrs":
            records, metrics = _derive_mgrs(records, step)
        elif operation == "normalize":
            records = _normalize_records(records, step.get("fields", []))
        elif operation == "classify":
            records = _classify_records(records, step)
        elif operation == "summarize":
            records = _summarize_records(records, step)
        elif operation == "map_to_ontology":
            records, metrics = hydrate_objects(
                db,
                records,
                step,
                pipeline_id=pipeline.id,
                run_id=run_id,
                source_asset_id=input_asset.id,
            )
        elif operation == "link_objects":
            records, metrics = hydrate_links(db, records, step)
        elif operation == "join":
            right_asset = db.query(models.DataAsset).filter(models.DataAsset.id == step["right_asset_id"]).first()
            if not right_asset:
                raise ValueError(f"join right_asset_id '{step.get('right_asset_id')}' not found")
            records = _join_pipeline_records(records, right_asset.records or [], step)
            metrics = {"joined_with": right_asset.id, "right_rows": len(right_asset.records or [])}
        elif operation == "union":
            other = db.query(models.DataAsset).filter(models.DataAsset.id == step["asset_id"]).first()
            if not other:
                raise ValueError(f"union asset_id '{step.get('asset_id')}' not found")
            records = records + copy.deepcopy(other.records or [])
            metrics = {"unioned_with": other.id, "added_rows": len(other.records or [])}
        elif operation in {"aggregate", "group_by"}:
            records = _aggregate_pipeline_records(records, step)
            metrics = {"groups": len(records)}
        elif operation in {"dedupe", "distinct"}:
            records = _dedupe_pipeline_records(records, step.get("keys", []))
        elif operation == "cast":
            field = step["field"]
            to = step["to"]
            records = [{**record, field: _cast_value(record.get(field), to)} for record in records]
        elif operation == "rename":
            mapping = step.get("mapping", {})
            records = [{mapping.get(k, k): v for k, v in record.items()} for record in records]
        elif operation == "sort":
            field = step["field"]
            records = sorted(records, key=lambda r: _pipeline_sort_key(r.get(field)), reverse=bool(step.get("desc")))
        elif operation == "limit":
            records = records[: int(step.get("count", len(records)))]
        else:
            raise ValueError(f"Unsupported pipeline operation '{operation}'")

        for key, value in metrics.items():
            if isinstance(value, int):
                aggregate_metrics[key] = aggregate_metrics.get(key, 0) + value

        step_lineage.append({
            "index": index,
            "operation": operation,
            "records_in": records_in,
            "records_out": len(records),
            "metrics": metrics,
        })

    lineage = {
        "input_asset_id": input_asset.id,
        "pipeline_id": pipeline.id,
        "pipeline_run_id": run_id,
        "steps": step_lineage,
    }
    return records, lineage, aggregate_metrics


def _expectation_result(name: str, failures: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "name": name,
        "status": "FAIL" if failures else "PASS",
        "failure_count": len(failures),
        "failures": failures[:50],
    }


def _expectation_items(expectations: Any) -> List[Dict[str, Any]]:
    if isinstance(expectations, list):
        return [item for item in expectations if isinstance(item, dict)]
    if not isinstance(expectations, dict):
        return []

    items: List[Dict[str, Any]] = []
    for key, value in expectations.items():
        if key in {"row_count_min", "row_count_max"}:
            items.append({"type": key, "value": value})
        elif key in {"required_fields", "non_null", "unique"}:
            items.append({"type": key, "fields": value})
        elif key in {"allowed_values", "regex", "min", "max", "type"}:
            for field, rule in (value or {}).items():
                items.append({"type": key, "field": field, "value": rule})
    return items


def evaluate_data_expectations(records: List[Dict[str, Any]], expectations: Any) -> Dict[str, Any]:
    rows = records or []
    checks: List[Dict[str, Any]] = []

    for item in _expectation_items(expectations):
        check_type = item.get("type")
        failures: List[Dict[str, Any]] = []

        if check_type == "row_count_min":
            threshold = int(item.get("value", 0))
            if len(rows) < threshold:
                failures.append({"message": f"Expected at least {threshold} rows, got {len(rows)}"})
            checks.append(_expectation_result("row_count_min", failures))
            continue

        if check_type == "row_count_max":
            threshold = int(item.get("value", 0))
            if len(rows) > threshold:
                failures.append({"message": f"Expected at most {threshold} rows, got {len(rows)}"})
            checks.append(_expectation_result("row_count_max", failures))
            continue

        if check_type in {"required_fields", "non_null", "unique"}:
            fields = item.get("fields", [])
            if isinstance(fields, str):
                fields = [fields]
        else:
            fields = [item.get("field")]

        if check_type == "required_fields":
            for row_index, row in enumerate(rows):
                for field in fields:
                    if field not in row:
                        failures.append({"row_index": row_index, "field": field, "message": "Missing required field"})
        elif check_type == "non_null":
            for row_index, row in enumerate(rows):
                for field in fields:
                    if row.get(field) is None:
                        failures.append({"row_index": row_index, "field": field, "message": "Field is null"})
        elif check_type == "unique":
            for field in fields:
                seen: Dict[str, int] = {}
                for row_index, row in enumerate(rows):
                    marker = json.dumps(row.get(field), sort_keys=True, default=str)
                    if marker in seen:
                        failures.append({
                            "row_index": row_index,
                            "field": field,
                            "message": f"Duplicate value first seen at row {seen[marker]}",
                            "value": row.get(field),
                        })
                    else:
                        seen[marker] = row_index
        elif check_type == "allowed_values":
            field = item.get("field")
            allowed = set(item.get("value") or [])
            for row_index, row in enumerate(rows):
                if row.get(field) not in allowed:
                    failures.append({
                        "row_index": row_index,
                        "field": field,
                        "message": "Value is not allowed",
                        "value": row.get(field),
                    })
        elif check_type == "regex":
            field = item.get("field")
            pattern = str(item.get("value", ""))
            for row_index, row in enumerate(rows):
                if not re.search(pattern, str(row.get(field) or "")):
                    failures.append({
                        "row_index": row_index,
                        "field": field,
                        "message": "Value does not match regex",
                        "value": row.get(field),
                    })
        elif check_type in {"min", "max"}:
            field = item.get("field")
            threshold = float(item.get("value", 0))
            for row_index, row in enumerate(rows):
                value = row.get(field)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    failures.append({"row_index": row_index, "field": field, "message": "Value is not numeric", "value": value})
                    continue
                if check_type == "min" and value < threshold:
                    failures.append({"row_index": row_index, "field": field, "message": f"Value is below {threshold}", "value": value})
                if check_type == "max" and value > threshold:
                    failures.append({"row_index": row_index, "field": field, "message": f"Value is above {threshold}", "value": value})
        elif check_type == "type":
            field = item.get("field")
            declared_type = item.get("value")
            for row_index, row in enumerate(rows):
                if not _matches_type(row.get(field), declared_type):
                    failures.append({
                        "row_index": row_index,
                        "field": field,
                        "message": f"Expected {declared_type}, got {type(row.get(field)).__name__}",
                        "value": row.get(field),
                    })

        checks.append(_expectation_result(str(check_type), failures))

    failure_count = sum(check["failure_count"] for check in checks)
    return {
        "status": "FAIL" if failure_count else "PASS",
        "records_checked": len(rows),
        "summary": {
            "checks": len(checks),
            "passed": sum(1 for check in checks if check["status"] == "PASS"),
            "failed": sum(1 for check in checks if check["status"] == "FAIL"),
            "failure_count": failure_count,
        },
        "checks": checks,
    }


def _validation_issue(
    issues: List[Dict[str, Any]],
    *,
    severity: str,
    code: str,
    resource_type: str,
    resource_id: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    issues.append({
        "severity": severity,
        "code": code,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "message": message,
        "details": details or {},
    })


def validate_ontology_integrity(db: Session, project_id: Optional[str] = None) -> Dict[str, Any]:
    from . import object_writes

    issues: List[Dict[str, Any]] = []
    def project_rows(model: Any) -> List[Any]:
        query = db.query(model)
        if project_id is not None and hasattr(model, "project_id"):
            query = query.filter(model.project_id == project_id)
        return query.all()

    object_types = {item.id: item for item in project_rows(models.ObjectType)}
    link_types = {item.id: item for item in project_rows(models.LinkType)}
    objects = {item.id: item for item in project_rows(models.ObjectInstance)}
    # Every table read here is read through `project_rows`. Actions, agents, logic
    # functions and eval suites were read across every project, so validating one
    # project listed other projects' agents and logic by id and reported them as broken:
    # they were checked against this project's object types, which they never name.
    actions = {item.id: item for item in project_rows(models.ActionType)}
    data_assets = {item.id: item for item in project_rows(models.DataAsset)}
    pipelines = {item.id: item for item in project_rows(models.PipelineDefinition)}
    agents = {item.id: item for item in project_rows(models.AgentDefinition)}
    saved_object_sets = {item.id: item for item in project_rows(models.SavedObjectSet)}
    map_layers = {item.id: item for item in project_rows(models.MapLayerDefinition)}

    # Each object type's schema is resolved once, from profiles read in one statement, rather than
    # one profile read per type that has objects (the suite-cost census at 0079).
    schemas: Dict[str, Dict[str, Any]] = {}
    profiles: Optional[Dict[str, Any]] = None
    if object_types and object_writes._profiles_table_present(db):
        from . import ontology_core

        profiles = {row.object_type_id: row for row in db.query(ontology_core.ObjectTypeProfile).filter(
            ontology_core.ObjectTypeProfile.object_type_id.in_(sorted(object_types))).all()}

    def _schema_of(object_type: Any) -> Dict[str, Any]:
        if object_type.id not in schemas:
            if profiles is None:
                schemas[object_type.id] = {name: spec for name, spec in (object_type.properties or {}).items()
                                           if not str(name).startswith("__")}
            else:
                from . import ontology_runtime_v1

                schemas[object_type.id] = ontology_runtime_v1._property_specs(db, object_type, profiles)[0]
        return schemas[object_type.id]

    for object_type in object_types.values():
        if not isinstance(object_type.properties, dict):
            _validation_issue(
                issues,
                severity="ERROR",
                code="object_type_schema_not_dict",
                resource_type="object_type",
                resource_id=object_type.id,
                message="Object type properties must be a schema dictionary.",
            )
            continue
        for field, definition in (object_type.properties or {}).items():
            declared_type = _schema_type(definition)
            if declared_type and declared_type not in {"any", "string", "integer", "number", "boolean", "array", "object", "json", "geometry", "geojson"}:
                _validation_issue(
                    issues,
                    severity="WARN",
                    code="object_type_unknown_field_type",
                    resource_type="object_type",
                    resource_id=object_type.id,
                    message=f"Property '{field}' uses unknown type '{declared_type}'.",
                )

    for link_type in link_types.values():
        if link_type.source_object_type_id not in object_types:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_type_missing_source_type",
                resource_type="link_type",
                resource_id=link_type.id,
                message=f"Source object type '{link_type.source_object_type_id}' does not exist.",
            )
        if link_type.target_object_type_id not in object_types:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_type_missing_target_type",
                resource_type="link_type",
                resource_id=link_type.id,
                message=f"Target object type '{link_type.target_object_type_id}' does not exist.",
            )
        if (link_type.cardinality or "").upper() not in {"ONE_TO_ONE", "ONE_TO_MANY", "MANY_TO_ONE", "MANY_TO_MANY"}:
            _validation_issue(
                issues,
                severity="WARN",
                code="link_type_unknown_cardinality",
                resource_type="link_type",
                resource_id=link_type.id,
                message=f"Cardinality '{link_type.cardinality}' is not one of the supported cardinalities.",
            )

    for obj in objects.values():
        object_type = object_types.get(obj.object_type_id)
        if not object_type:
            _validation_issue(
                issues,
                severity="ERROR",
                code="object_missing_type",
                resource_type="object_instance",
                resource_id=obj.id,
                message=f"Object type '{obj.object_type_id}' does not exist.",
            )
            continue
        if not isinstance(obj.properties, dict):
            _validation_issue(
                issues,
                severity="ERROR",
                code="object_properties_not_dict",
                resource_type="object_instance",
                resource_id=obj.id,
                message="Object instance properties must be a dictionary.",
            )
            continue
        for error in object_writes._validate_against(object_type, obj.properties or {}, _schema_of(object_type)):
            _validation_issue(
                issues,
                severity="ERROR",
                code="object_property_validation_failed",
                resource_type="object_instance",
                resource_id=obj.id,
                message=error,
            )
        if obj.source_asset_id and obj.source_asset_id not in data_assets:
            _validation_issue(
                issues,
                severity="WARN",
                code="object_missing_source_asset",
                resource_type="object_instance",
                resource_id=obj.id,
                message=f"Source asset '{obj.source_asset_id}' does not exist.",
            )

    links = project_rows(models.LinkInstance)
    # Each project's hierarchy, from the types already read: an end takes its type or a type below
    # it in the link type's project (F2), with no further read.
    types_by_project: Dict[str, List[Tuple[str, Any]]] = {}
    for object_type in object_types.values():
        types_by_project.setdefault(object_type.project_id, []).append((object_type.id, object_type.properties))
    ancestries = {project: type_hierarchy.Ancestry(None, project, rows) for project, rows in types_by_project.items()}

    def _end_ok(object_type_id: str, end_type_id: str, link_project: str) -> bool:
        ancestry = ancestries.get(link_project)
        return object_type_id == end_type_id or (ancestry is not None and ancestry.is_a(object_type_id, end_type_id))

    source_counts: Dict[Tuple[str, str], int] = {}
    target_counts: Dict[Tuple[str, str], int] = {}
    for link in links:
        link_type = link_types.get(link.link_type_id)
        source = objects.get(link.source_object_id)
        target = objects.get(link.target_object_id)
        if not link_type:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_missing_type",
                resource_type="link_instance",
                resource_id=link.id,
                message=f"Link type '{link.link_type_id}' does not exist.",
            )
            continue
        if not source:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_missing_source_object",
                resource_type="link_instance",
                resource_id=link.id,
                message=f"Source object '{link.source_object_id}' does not exist.",
            )
        if not target:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_missing_target_object",
                resource_type="link_instance",
                resource_id=link.id,
                message=f"Target object '{link.target_object_id}' does not exist.",
            )
        if source and not _end_ok(source.object_type_id, link_type.source_object_type_id, link_type.project_id):
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_source_type_mismatch",
                resource_type="link_instance",
                resource_id=link.id,
                message=f"Source object type '{source.object_type_id}' is not link source type '{link_type.source_object_type_id}' or a type below it.",
            )
        if target and not _end_ok(target.object_type_id, link_type.target_object_type_id, link_type.project_id):
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_target_type_mismatch",
                resource_type="link_instance",
                resource_id=link.id,
                message=f"Target object type '{target.object_type_id}' is not link target type '{link_type.target_object_type_id}' or a type below it.",
            )
        source_counts[(link.link_type_id, link.source_object_id)] = source_counts.get((link.link_type_id, link.source_object_id), 0) + 1
        target_counts[(link.link_type_id, link.target_object_id)] = target_counts.get((link.link_type_id, link.target_object_id), 0) + 1

    for (link_type_id, source_id), count in source_counts.items():
        cardinality = (link_types.get(link_type_id).cardinality if link_types.get(link_type_id) else "").upper()
        if cardinality in {"ONE_TO_ONE", "MANY_TO_ONE"} and count > 1:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_cardinality_source_violation",
                resource_type="link_type",
                resource_id=link_type_id,
                message=f"Source object '{source_id}' has {count} links but cardinality is {cardinality}.",
            )
    for (link_type_id, target_id), count in target_counts.items():
        cardinality = (link_types.get(link_type_id).cardinality if link_types.get(link_type_id) else "").upper()
        if cardinality in {"ONE_TO_ONE", "ONE_TO_MANY"} and count > 1:
            _validation_issue(
                issues,
                severity="ERROR",
                code="link_cardinality_target_violation",
                resource_type="link_type",
                resource_id=link_type_id,
                message=f"Target object '{target_id}' has {count} links but cardinality is {cardinality}.",
            )

    for action in actions.values():
        if not isinstance(action.parameters, dict):
            _validation_issue(issues, severity="ERROR", code="action_parameters_not_dict", resource_type="action_type", resource_id=action.id, message="Action parameters must be a dictionary.")
        if not isinstance(action.rules, dict):
            _validation_issue(issues, severity="ERROR", code="action_rules_not_dict", resource_type="action_type", resource_id=action.id, message="Action rules must be a dictionary.")
            continue
        for mutation in (action.rules or {}).get("object_mutations", []):
            object_type_id = mutation.get("object_type_id")
            object_type = object_types.get(object_type_id)
            if not object_type:
                _validation_issue(
                    issues,
                    severity="ERROR",
                    code="action_mutation_missing_object_type",
                    resource_type="action_type",
                    resource_id=action.id,
                    message=f"Mutation references missing object type '{object_type_id}'.",
                )
                continue
            if mutation.get("object_id_param") and mutation["object_id_param"] not in (action.parameters or {}):
                _validation_issue(
                    issues,
                    severity="WARN",
                    code="action_mutation_unknown_object_id_param",
                    resource_type="action_type",
                    resource_id=action.id,
                    message=f"Mutation object_id_param '{mutation['object_id_param']}' is not declared in action parameters.",
                )
            for field, expression in (mutation.get("set") or {}).items():
                if field not in (object_type.properties or {}):
                    _validation_issue(
                        issues,
                        severity="WARN",
                        code="action_mutation_unknown_property",
                        resource_type="action_type",
                        resource_id=action.id,
                        message=f"Mutation sets '{field}', which is not declared on object type '{object_type_id}'.",
                    )
                    continue
                if isinstance(expression, dict) and "value" in expression:
                    declared_type = _schema_type((object_type.properties or {}).get(field))
                    if not _matches_type(expression.get("value"), declared_type):
                        _validation_issue(
                            issues,
                            severity="ERROR",
                            code="action_mutation_literal_type_mismatch",
                            resource_type="action_type",
                            resource_id=action.id,
                            message=f"Mutation literal for '{field}' does not match declared type '{declared_type}'.",
                        )

    for pipeline in pipelines.values():
        if pipeline.input_asset_id not in data_assets:
            _validation_issue(issues, severity="ERROR", code="pipeline_missing_input_asset", resource_type="pipeline", resource_id=pipeline.id, message=f"Input asset '{pipeline.input_asset_id}' does not exist.")
        if pipeline.output_asset_id and pipeline.output_asset_id not in data_assets:
            _validation_issue(issues, severity="WARN", code="pipeline_missing_output_asset", resource_type="pipeline", resource_id=pipeline.id, message=f"Output asset '{pipeline.output_asset_id}' does not exist yet.")
        if not isinstance(pipeline.steps, list):
            _validation_issue(issues, severity="ERROR", code="pipeline_steps_not_list", resource_type="pipeline", resource_id=pipeline.id, message="Pipeline steps must be a list.")
            continue
        for index, step in enumerate(pipeline.steps or []):
            operation = step.get("operation") or step.get("type") if isinstance(step, dict) else None
            if operation not in PIPELINE_OPERATIONS:
                _validation_issue(issues, severity="ERROR", code="pipeline_unknown_operation", resource_type="pipeline", resource_id=pipeline.id, message=f"Step {index} uses unsupported operation '{operation}'.")
            if operation == "map_to_ontology":
                object_type_id = step.get("object_type_id")
                object_type = object_types.get(object_type_id)
                if not object_type:
                    _validation_issue(issues, severity="ERROR", code="pipeline_missing_object_type", resource_type="pipeline", resource_id=pipeline.id, message=f"Step {index} references missing object type '{object_type_id}'.")
                    continue
                for field in (step.get("property_map") or {}).keys():
                    if field not in (object_type.properties or {}):
                        _validation_issue(issues, severity="WARN", code="pipeline_unknown_object_property", resource_type="pipeline", resource_id=pipeline.id, message=f"Step {index} maps unknown property '{field}' for object type '{object_type_id}'.")
            if operation == "link_objects" and step.get("link_type_id") not in link_types:
                _validation_issue(issues, severity="ERROR", code="pipeline_missing_link_type", resource_type="pipeline", resource_id=pipeline.id, message=f"Step {index} references missing link type '{step.get('link_type_id')}'.")

    for asset in data_assets.values():
        if not isinstance(asset.asset_schema, dict):
            _validation_issue(issues, severity="ERROR", code="data_asset_schema_not_dict", resource_type="data_asset", resource_id=asset.id, message="Data asset schema must be a dictionary.")
        if not isinstance(asset.records, list):
            _validation_issue(issues, severity="ERROR", code="data_asset_records_not_list", resource_type="data_asset", resource_id=asset.id, message="Data asset records must be a list.")

    for agent in agents.values():
        for object_type_id in agent.allowed_object_types or []:
            if object_type_id not in object_types:
                _validation_issue(issues, severity="ERROR", code="agent_missing_allowed_object_type", resource_type="agent", resource_id=agent.id, message=f"Allowed object type '{object_type_id}' does not exist.")
        for action_id in agent.allowed_actions or []:
            if action_id not in actions:
                _validation_issue(issues, severity="ERROR", code="agent_missing_allowed_action", resource_type="agent", resource_id=agent.id, message=f"Allowed action '{action_id}' does not exist.")
        if agent.model_endpoint_id:
            endpoint = db.get(models.ModelEndpoint, agent.model_endpoint_id)
            # Running an agent refuses an endpoint from another project (409), so the
            # report names that as the error it is rather than calling the agent sound.
            # It does not say whether such an endpoint exists, only that this agent
            # cannot use it.
            if endpoint is None or endpoint.project_id != agent.project_id:
                _validation_issue(issues, severity="ERROR", code="agent_missing_model_endpoint", resource_type="agent", resource_id=agent.id, message=f"Model endpoint '{agent.model_endpoint_id}' does not exist in this agent's project.")

    for saved in saved_object_sets.values():
        if saved.object_type_id not in object_types:
            _validation_issue(
                issues,
                severity="ERROR",
                code="saved_object_set_missing_object_type",
                resource_type="saved_object_set",
                resource_id=saved.id,
                message=f"Saved object set references missing object type '{saved.object_type_id}'.",
            )
        if not isinstance(saved.filters, (dict, list)):
            _validation_issue(
                issues,
                severity="ERROR",
                code="saved_object_set_invalid_filters",
                resource_type="saved_object_set",
                resource_id=saved.id,
                message="Saved object set filters must be a dictionary or list.",
            )

    for layer in map_layers.values():
        if layer.object_type_id not in object_types:
            _validation_issue(
                issues,
                severity="ERROR",
                code="map_layer_missing_object_type",
                resource_type="map_layer",
                resource_id=layer.id,
                message=f"Map layer references missing object type '{layer.object_type_id}'.",
            )
        if layer.saved_object_set_id and layer.saved_object_set_id not in saved_object_sets:
            _validation_issue(
                issues,
                severity="ERROR",
                code="map_layer_missing_saved_object_set",
                resource_type="map_layer",
                resource_id=layer.id,
                message=f"Map layer references missing saved object set '{layer.saved_object_set_id}'.",
            )
        if not isinstance(layer.filters, (dict, list)):
            _validation_issue(
                issues,
                severity="ERROR",
                code="map_layer_invalid_filters",
                resource_type="map_layer",
                resource_id=layer.id,
                message="Map layer filters must be a dictionary or list.",
            )
        if not isinstance(layer.style, dict):
            _validation_issue(
                issues,
                severity="ERROR",
                code="map_layer_invalid_style",
                resource_type="map_layer",
                resource_id=layer.id,
                message="Map layer style must be a dictionary.",
            )

    logic_functions = project_rows(models.LogicFunction)
    for logic in logic_functions:
        if not isinstance(logic.blocks, list):
            _validation_issue(issues, severity="ERROR", code="logic_blocks_not_list", resource_type="logic_function", resource_id=logic.id, message="Logic blocks must be a list.")
            continue
        for index, block in enumerate(logic.blocks or []):
            block_type = block.get("type") or block.get("operation") if isinstance(block, dict) else None
            if block_type == "retrieve_context":
                for object_type_id in block.get("object_types", []):
                    if object_type_id not in object_types:
                        _validation_issue(issues, severity="ERROR", code="logic_missing_context_object_type", resource_type="logic_function", resource_id=logic.id, message=f"Block {index} references missing object type '{object_type_id}'.")
            if block_type == "propose_action" and block.get("action_type_id") not in actions:
                _validation_issue(issues, severity="ERROR", code="logic_missing_action", resource_type="logic_function", resource_id=logic.id, message=f"Block {index} references missing action '{block.get('action_type_id')}'.")

    # A legacy automation records no project; it runs in the project its condition and
    # effect name (see `_legacy_automation_project_id`), so it is validated there only.
    automations = []
    automation_query = db.query(models.AutomationDefinition)
    if project_id is not None:
        # Rows recorded in another project are skipped in SQL; only one with none is worked out.
        automation_query = automation_query.filter(or_(models.AutomationDefinition.project_id == project_id,
                                                       models.AutomationDefinition.project_id.is_(None)))
    for automation in automation_query.all():
        if project_id is not None:
            try:
                if _legacy_automation_project_id(db, automation) != project_id:
                    continue
            except ValueError:
                continue
        automations.append(automation)
    for automation in automations:
        condition = automation.condition or {}
        effect = automation.effect or {}
        if condition.get("type") == "object_count" and condition.get("object_type_id") not in object_types:
            _validation_issue(issues, severity="ERROR", code="automation_missing_condition_object_type", resource_type="automation", resource_id=automation.id, message=f"Condition references missing object type '{condition.get('object_type_id')}'.")
        if effect.get("action_type_id") and effect.get("action_type_id") not in actions:
            _validation_issue(issues, severity="ERROR", code="automation_missing_effect_action", resource_type="automation", resource_id=automation.id, message=f"Effect references missing action '{effect.get('action_type_id')}'.")

    eval_suites = project_rows(models.EvalSuite)
    for suite in eval_suites:
        if suite.target_agent_id not in agents:
            _validation_issue(issues, severity="ERROR", code="eval_missing_target_agent", resource_type="eval_suite", resource_id=suite.id, message=f"Target agent '{suite.target_agent_id}' does not exist.")

    summary = {
        "errors": sum(1 for issue in issues if issue["severity"] == "ERROR"),
        "warnings": sum(1 for issue in issues if issue["severity"] == "WARN"),
        "checked": {
            "object_types": len(object_types),
            "object_instances": len(objects),
            "link_types": len(link_types),
            "link_instances": len(links),
            "action_types": len(actions),
            "data_assets": len(data_assets),
            "pipelines": len(pipelines),
            "agents": len(agents),
            "saved_object_sets": len(saved_object_sets),
            "map_layers": len(map_layers),
            "logic_functions": len(logic_functions),
            "automations": len(automations),
            "eval_suites": len(eval_suites),
        },
    }
    return {
        "status": "FAIL" if summary["errors"] else "PASS",
        "summary": summary,
        "issues": issues,
    }


def apply_action_mutations(
    db: Session,
    *,
    action_type: models.ActionType,
    parameters: Dict[str, Any],
    actor: str,
) -> List[str]:
    rules = action_type.rules or {}
    mutations = rules.get("object_mutations", [])
    mutated_ids: List[str] = []
    from . import object_writes, semantic_scope

    for mutation in mutations:
        object_type_id = mutation["object_type_id"]
        object_type = db.query(models.ObjectType).filter(models.ObjectType.id == object_type_id).first()
        if not object_type:
            raise ValueError(f"ObjectType '{object_type_id}' not found")
        # The write below lands in the type's project, so an action naming another
        # project's type wrote there. `POST /action-types` refuses such a rule, but rules
        # also arrive by package install, version restore and the generator, and this is
        # the one place every caller (actions, automations, Workshop, Slate, logic) runs.
        if semantic_scope.object_type_project(object_type) != (action_type.project_id or "default"):
            raise ValueError(f"ObjectType '{object_type_id}' belongs to another project")

        object_id = resolve_value(mutation.get("object_id"), parameters)
        if not object_id and mutation.get("object_id_param"):
            object_id = parameters.get(mutation["object_id_param"])
        if not object_id:
            raise ValueError("Action mutation could not resolve object id")

        existing = db.query(models.ObjectInstance).filter(models.ObjectInstance.id == str(object_id)).first()
        if not existing and not mutation.get("create_if_missing"):
            raise ValueError(f"ObjectInstance '{object_id}' not found")
        if existing and existing.project_id not in semantic_scope.instance_projects(
                object_type, semantic_scope.object_type_project(object_type)):
            raise ValueError(f"ObjectInstance '{object_id}' belongs to another project")
        # The mutation names a type and validates against it; an object of another type
        # with the id would take this type's properties and keep its own type.
        if existing and existing.object_type_id != object_type_id:
            raise ValueError(f"ObjectInstance '{object_id}' belongs to another object type")

        updates = {
            field: resolve_value(expression, parameters)
            for field, expression in (mutation.get("set") or {}).items()
        }
        next_properties = {**(existing.properties or {} if existing else {}), **updates}

        # Validated here, before the write, so this function keeps the contract it
        # has always had. Six callers catch ValueError; the chokepoint raises
        # HTTPException, which would pass through every one of them as a 422
        # instead of the error each converts. Checking first makes the
        # chokepoint's own 422 unreachable rather than merely unlikely.
        errors = object_writes.validate(db, object_type, next_properties)
        if errors:
            raise ValueError("; ".join(errors))

        lineage = {"last_action_id": action_type.id, "last_action_actor": actor}
        if existing is None:
            existing = object_writes.create_object(
                db,
                object_id=str(object_id),
                object_type_id=object_type_id,
                project_id=object_type.project_id,
                properties=next_properties,
                lineage={"created_by_action": action_type.id, **lineage},
                actor=actor,
                event_type="action.object.mutated",
                source_type="action_type",
                source_id=action_type.id,
                evidence={"action_type_id": action_type.id},
                object_type=object_type,
                now=now_ts(),
            )
        else:
            object_writes.update_object(
                db,
                existing,
                properties=updates,
                actor=actor,
                event_type="action.object.mutated",
                source_type="action_type",
                source_id=action_type.id,
                lineage=lineage,
                evidence={"action_type_id": action_type.id},
                now=now_ts(),
            )
        mutated_ids.append(existing.id)

    return mutated_ids


def build_context_pack(
    db: Session,
    *,
    allowed_object_types: List[str],
    filters: Optional[Dict[str, Any]] = None,
    limit: int = 5,
    project_id: Optional[str] = None,
    mask: Any = None,
    with_links: bool = False,
    prompt: Optional[str] = None,
) -> Dict[str, Any]:
    """Each allowed type's first current objects, for an agent to read.

    `mask` is the caller's `property_masking.PropertyMask` (R16 of GOAL_REPAIR): a filter on a
    masked property is refused, since which objects it keeps answers the value, and the objects
    come back masked. None reads raw, for a caller that writes rather than shows.

    With `with_links`, each object also carries, under `linked`, the one object each of its
    many-to-one links names among the allowed types, with that object's properties, and under
    `linked_from` the first few objects that name it (PLAN_FILE_SOURCES_2027-01-02): a holding
    shows the trade decision on its ticker and the decision the holdings of its ticker, so a
    question across two files is answered from one row.

    With `prompt` (the question an agent is asked), the rows whose values hold the question's
    words come first, up to CONTEXT_MATCHED_MAX of a type, before the first rows fill the rest:
    a question about COST is answered from COST's rows, not from the five that happen to come first.
    """
    filters = filters or {}
    object_type_ids = allowed_object_types
    if not object_type_ids:
        type_query = db.query(models.ObjectType)
        if project_id is not None:
            type_query = type_query.filter(models.ObjectType.project_id == project_id)
        object_type_ids = [row.id for row in type_query.all()]

    packs = []
    for object_type_id in object_type_ids:
        if mask is not None and isinstance(filters.get(object_type_id), dict):
            mask.refuse(object_type_id, {"filter": list(filters[object_type_id])})
        # Retired objects are not current: an agent shown them answered with old values (file-data
        # eval of PLAN_FILE_SOURCES_2027-01-01: a support level the file no longer held).
        object_query = db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == object_type_id,
                                                              models.ObjectInstance.is_active.is_(True))
        if project_id is not None:
            object_query = object_query.filter(models.ObjectInstance.project_id == project_id)

        object_filters = filters.get(object_type_id, {}) if isinstance(filters.get(object_type_id), dict) else {}
        # A pack shows the first `limit` objects. Reading the whole type to keep a
        # handful made an agent's context cost grow with the table; stop at the limit.
        wanted = max(0, int(limit))
        matched, matched_order = (_prompt_rows(db, object_query, object_type_id, prompt, mask, project_id)
                                  if prompt and wanted and not object_filters else ([], None))
        matched_ids = {obj.id for obj in matched}
        if matched:
            chosen = {obj.id for obj in matched}
            objects = matched + [obj for obj in object_query.order_by(models.ObjectInstance.id).limit(wanted + len(matched)).all()
                                 if obj.id not in chosen][:max(0, wanted - len(matched))]
        elif not object_filters:
            objects = object_query.limit(wanted).all() if wanted else []
        else:
            objects = []
            if wanted:
                for obj in object_query.yield_per(500):
                    if all((obj.properties or {}).get(key) == value for key, value in object_filters.items()):
                        objects.append(obj)
                        if len(objects) >= wanted:
                            break

        ordered = None
        if matched and matched_order is not None:
            ordered = {"property": matched_order[0], "first": "largest" if matched_order[1] else "smallest",
                       "rows": "the rows the question names"}
        packs.append({
            "object_type_id": object_type_id,
            **({"ordered_by": ordered} if ordered else {}),
            "objects": [
                {
                    "id": obj.id,
                    "properties": obj.properties if mask is None else mask.properties(object_type_id, obj.properties),
                    "lineage": obj.lineage if mask is None else mask.lineage(object_type_id, obj.lineage),
                    **({"matched": True} if obj.id in matched_ids else {}),
                }
                for obj in objects[:max(limit, len(matched))]
            ],
        })

    if with_links and project_id is not None:
        _linked_context(db, packs, set(object_type_ids), project_id, mask)
    return {"packs": packs, "filters": filters, "limit": limit, "project_id": project_id}


CONTEXT_MATCHED_MAX = 10
CONTEXT_MATCH_SCAN = 400
PROMPT_TERMS_MAX = 12
_PROMPT_STOPWORDS = frozenset("""
a an and any are as at be been by can could did do does for from had has have how i in into is it its
me my no not of on or our show so than that the their them then there these this those to up was
we were what when where which who whom whose why will with would you your all each every give tell
list name find many much most least more less there hold holds held stock stocks
""".split())


def _prompt_terms(prompt: str) -> List[str]:
    """The words of a question that can name a row: not common words, two characters or more."""
    seen: List[str] = []
    for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9._\-]*[A-Za-z0-9]", prompt or ""):
        lowered = word.lower()
        if lowered in _PROMPT_STOPWORDS or lowered in seen:
            continue
        seen.append(lowered)
        if len(seen) >= PROMPT_TERMS_MAX:
            break
    return seen


def _prompt_rows(db: Session, object_query: Any, object_type_id: str, prompt: str, mask: Any,
                 project_id: Optional[str] = None) -> Tuple[List[Any], Optional[Tuple[str, bool]]]:
    """The rows of a type whose values hold the question's words, most words first, at most
    CONTEXT_MATCHED_MAX. A word that is one of the type's property names is left out (every row
    holds it as a key), and so is a masked property's value, which must not decide what is shown.
    When the question asks for the most or the least of a number property ("the most shares"),
    rows that name as many words come largest (or smallest) first; the property is returned."""
    type_query = db.query(models.ObjectType.properties).filter(models.ObjectType.id == object_type_id)
    if project_id is not None:
        type_query = type_query.filter(models.ObjectType.project_id == project_id)
    schema = type_query.first()
    names = {str(name).lower() for name in ((schema[0] or {}) if schema else {})}
    terms = [term for term in _prompt_terms(prompt) if term not in names]
    if not terms:
        return [], None
    text = cast(models.ObjectInstance.properties, String)
    candidates = (object_query.filter(or_(*[text.ilike("%" + term.replace("\\", "\\\\").replace("%", "\\%")
                                                         .replace("_", "\\_") + "%", escape="\\") for term in terms]))
                  .order_by(models.ObjectInstance.id).limit(CONTEXT_MATCH_SCAN).all())
    scored = []
    for obj in candidates:
        properties = obj.properties or {}
        words = set()
        for name, value in properties.items():
            if mask is not None and mask.is_masked(object_type_id, name):
                continue
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                words.update(part for part in re.split(r"[^a-z0-9._\-]+", str(value).lower()) if part)
        score = sum(1 for term in terms if term in words)
        if score:
            scored.append((-score, obj.id, obj))
    order = _prompt_order(prompt, schema[0] if schema else {}, object_type_id, mask)
    if order is not None:
        name, largest_first = order

        def ranked(item: Tuple[int, str, Any]) -> Tuple[int, int, float, str]:
            value = (item[2].properties or {}).get(name)
            number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
            return (item[0], number is None, -(number or 0.0) if largest_first else (number or 0.0), item[1])

        scored.sort(key=ranked)
    else:
        scored.sort(key=lambda item: (item[0], item[1]))
    rows = [obj for _score, _id, obj in scored[:CONTEXT_MATCHED_MAX]]
    return rows, (order if rows else None)


_LARGEST_WORDS = frozenset(("most", "largest", "biggest", "highest", "top", "max", "maximum", "greatest", "more"))
_SMALLEST_WORDS = frozenset(("least", "smallest", "lowest", "min", "minimum", "fewest", "less"))


def _prompt_order(prompt: Optional[str], schema: Any, object_type_id: str, mask: Any) -> Optional[Tuple[str, bool]]:
    """When a question asks for the most or the least of a number property the type declares
    ("the most shares"), that property and whether the largest comes first; else None. A masked
    property is never used to order rows."""
    words = [word.lower() for word in re.findall(r"[A-Za-z0-9_]+", prompt or "")]
    largest = any(word in _LARGEST_WORDS for word in words)
    smallest = any(word in _SMALLEST_WORDS for word in words)
    if largest == smallest or not isinstance(schema, dict):
        return None
    for name, spec in schema.items():
        kind = spec.get("type") if isinstance(spec, dict) else spec
        if kind not in ("integer", "number", "float", "int") or (mask is not None and mask.is_masked(object_type_id, name)):
            continue
        lowered = str(name).lower()
        if any(word in (lowered, lowered + "s", lowered.rstrip("s")) for word in words):
            return str(name), largest
    return None


CONTEXT_LINK_TYPES_MAX = 50
CONTEXT_LINKED_FROM_MAX = 5


def _linked_context(db: Session, packs: List[Dict[str, Any]], allowed: set, project_id: str, mask: Any) -> None:
    """Add `linked` to the packs' objects: for each many-to-one (or one-to-one) link type from the
    object's type to another allowed type, the object it names, masked as the caller reads it.
    Three bounded reads, whatever the number of types."""
    by_id = {obj["id"]: obj for pack in packs for obj in pack["objects"]}
    if not by_id:
        return
    link_types = {row.id: row for row in db.query(models.LinkType).filter(
        models.LinkType.project_id == project_id, models.LinkType.source_object_type_id.in_(sorted(allowed)),
        models.LinkType.target_object_type_id.in_(sorted(allowed)),
        models.LinkType.cardinality.in_(("MANY_TO_ONE", "ONE_TO_ONE"))).limit(CONTEXT_LINK_TYPES_MAX).all()}
    if not link_types:
        return
    pairs = (db.query(models.LinkInstance.link_type_id, models.LinkInstance.source_object_id,
                      models.LinkInstance.target_object_id)
             .filter(models.LinkInstance.project_id == project_id,
                     models.LinkInstance.link_type_id.in_(sorted(link_types)),
                     models.LinkInstance.source_object_id.in_(sorted(by_id)))
             .order_by(models.LinkInstance.id).limit(len(by_id) * len(link_types)).all())
    targets = sorted({target for _type, _source, target in pairs})
    found = {row.id: row for row in db.query(models.ObjectInstance.id, models.ObjectInstance.object_type_id,
                                              models.ObjectInstance.properties)
             .filter(models.ObjectInstance.project_id == project_id, models.ObjectInstance.id.in_(targets),
                     models.ObjectInstance.is_active.is_(True)).limit(len(targets)).all()} if targets else {}
    for link_type_id, source_id, target_id in pairs:
        target = found.get(target_id)
        if target is None:
            continue
        properties = target.properties or {}
        if mask is not None:
            properties = mask.properties(target.object_type_id, properties)
        by_id[source_id].setdefault("linked", {})[link_type_id] = {
            "id": target_id, "object_type_id": target.object_type_id, "properties": properties}
    # And the other way: the first few objects that name each context object (the holdings of a
    # decision's ticker), so a question that starts from the named side is answered too.
    incoming = (db.query(models.LinkInstance.link_type_id, models.LinkInstance.source_object_id,
                         models.LinkInstance.target_object_id)
                .filter(models.LinkInstance.project_id == project_id,
                        models.LinkInstance.link_type_id.in_(sorted(link_types)),
                        models.LinkInstance.target_object_id.in_(sorted(by_id)))
                .order_by(models.LinkInstance.id).limit(len(by_id) * len(link_types) * CONTEXT_LINKED_FROM_MAX).all())
    kept: Dict[Tuple[str, str], List[str]] = {}
    for link_type_id, source_id, target_id in incoming:
        names = kept.setdefault((target_id, link_type_id), [])
        if len(names) < CONTEXT_LINKED_FROM_MAX:
            names.append(source_id)
    sources = sorted({source_id for names in kept.values() for source_id in names})
    named_by = {row.id: row for row in db.query(models.ObjectInstance.id, models.ObjectInstance.object_type_id,
                                                 models.ObjectInstance.properties)
                .filter(models.ObjectInstance.project_id == project_id, models.ObjectInstance.id.in_(sources),
                        models.ObjectInstance.is_active.is_(True)).limit(len(sources)).all()} if sources else {}
    for (target_id, link_type_id), names in sorted(kept.items()):
        rows = []
        for source_id in names:
            row = named_by.get(source_id)
            if row is None:
                continue
            properties = row.properties or {}
            if mask is not None:
                properties = mask.properties(row.object_type_id, properties)
            rows.append({"id": source_id, "object_type_id": row.object_type_id, "properties": properties})
        if rows:
            by_id[target_id].setdefault("linked_from", {})[link_type_id] = rows


def plan_agent_session(
    db: Session,
    *,
    agent: models.AgentDefinition,
    user_prompt: str,
    filters: Optional[Dict[str, Any]] = None,
    max_context_objects: int = 5,
    mask: Any = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]], str]:
    context = build_context_pack(
        db,
        allowed_object_types=agent.allowed_object_types or [],
        filters=filters,
        limit=max_context_objects,
        project_id=agent.project_id,
        mask=mask,
    )
    try:
        from . import decision_intelligence
        context["decision_intelligence"] = decision_intelligence.build_decision_context(db, context, project_id=agent.project_id, mask=mask)
    except Exception as exc:
        context["decision_intelligence"] = {"error": str(exc), "object_risk": [], "duplicate_warnings": []}
    prompt = user_prompt.lower()
    action_ids = agent.allowed_actions or []
    proposed_actions: List[Dict[str, Any]] = []
    risk_requires_approval = bool((context.get("decision_intelligence") or {}).get("high_risk_object_ids"))

    for action_id in action_ids:
        action = db.query(models.ActionType).filter(models.ActionType.id == action_id).first()
        if not action:
            continue
        labels = {action.id.lower(), action.id.replace("_", " ").lower(), action.display_name.lower()}
        if any(label in prompt for label in labels):
            parameters = {
                name: None for name in (action.parameters or {}).keys()
            }
            requires_approval = bool(
                agent.approval_required
                or (action.rules or {}).get("requires_approval")
                or risk_requires_approval
            )
            rationale = "Prompt matched an allowed ontology action; parameters must be supplied or confirmed by a user."
            if risk_requires_approval:
                rationale += " Decision intelligence found high-risk context, so the action remains staged for approval."
            proposed_actions.append({
                "action_type_id": action.id,
                "display_name": action.display_name,
                "parameters": parameters,
                "requires_approval": requires_approval,
                "rationale": rationale,
            })

    plan = {
        "steps": [
            {"name": "retrieve_context", "status": "completed"},
            {"name": "inspect_decision_intelligence", "status": "completed"},
            {"name": "inspect_allowed_actions", "status": "completed"},
            {
                "name": "stage_action_for_review" if proposed_actions else "answer_from_context",
                "status": "completed",
            },
        ],
        "guardrails": {
            "allowed_object_types": agent.allowed_object_types,
            "allowed_actions": agent.allowed_actions,
            "approval_required": agent.approval_required,
            "high_risk_object_ids": (context.get("decision_intelligence") or {}).get("high_risk_object_ids", []),
        },
    }
    status = "ACTION_PROPOSED" if proposed_actions else "ANSWERED_WITH_CONTEXT"
    return context, plan, proposed_actions, status


def score_eval_case(session: models.AgentSession, case: Dict[str, Any]) -> Dict[str, Any]:
    expected_actions = set(case.get("expected_actions", []))
    actual_actions = {item.get("action_type_id") for item in (session.proposed_actions or [])}
    expected_context_types = set(case.get("expected_context_object_types", []))
    actual_context_types = {
        pack.get("object_type_id")
        for pack in (session.context or {}).get("packs", [])
        if pack.get("objects")
    }

    action_pass = expected_actions.issubset(actual_actions)
    context_pass = expected_context_types.issubset(actual_context_types)
    checks = [action_pass, context_pass]
    score = int(100 * sum(1 for check in checks if check) / len(checks))

    return {
        "case_id": case.get("id"),
        "prompt": case.get("prompt"),
        "score": score,
        "checks": {
            "expected_actions_found": action_pass,
            "expected_context_found": context_pass,
        },
        "actual_actions": sorted(action for action in actual_actions if action),
        "actual_context_object_types": sorted(item for item in actual_context_types if item),
    }


AIP_TOOL_CATALOG: List[Dict[str, str]] = [
    {
        "id": "aip_assist",
        "display_name": "AIP Assist",
        "public_palantir_equivalent": "AIP Assist sidebar and application integrations",
        "local_endpoint": "/aip/assist/query",
        "status": "implemented_local_equivalent",
        "notes": "Context-aware deterministic helper over local ontology metadata, actions, pipelines, and tool catalog.",
    },
    {
        "id": "aip_chatbot_studio",
        "display_name": "AIP Chatbot Studio",
        "public_palantir_equivalent": "AIP Chatbot Studio / former AIP Agent Studio",
        "local_endpoint": "/agents and /agents/{agent_id}/sessions",
        "status": "implemented_local_equivalent",
        "notes": "Scoped ontology context retrieval with allowed action proposal and approval staging.",
    },
    {
        "id": "aip_logic",
        "display_name": "AIP Logic",
        "public_palantir_equivalent": "No-code AI workflow/function builder",
        "local_endpoint": "/logic-functions and /logic-functions/{logic_id}/run",
        "status": "implemented_local_equivalent",
        "notes": "Block-based deterministic workflow runner over context, assist, document extraction, and action proposal blocks.",
    },
    {
        "id": "aip_evals",
        "display_name": "AIP Evals",
        "public_palantir_equivalent": "Evaluation suites and experiments for Logic/agent workflows",
        "local_endpoint": "/eval-suites and /eval-suites/{suite_id}/run",
        "status": "implemented_local_equivalent",
        "notes": "Deterministic checks for context retrieval and expected action proposal.",
    },
    {
        "id": "aip_threads",
        "display_name": "AIP Threads",
        "public_palantir_equivalent": "Ad-hoc LLM task workspace with documents/resources",
        "local_endpoint": "/threads and /threads/{thread_id}/messages",
        "status": "implemented_local_equivalent",
        "notes": "Stores threaded messages, document snippets, resources, and local assistant responses.",
    },
    {
        "id": "aip_model_catalog",
        "display_name": "AIP Model Catalog",
        "public_palantir_equivalent": "Discovery/orientation for Palantir-provided and custom models",
        "local_endpoint": "/model-endpoints",
        "status": "implemented_local_equivalent",
        "notes": "Governed model/provider metadata registry; local runtime does not call external LLMs by default.",
    },
    {
        "id": "palantir_mcp",
        "display_name": "Palantir MCP",
        "public_palantir_equivalent": "External AI IDE/agent context bridge",
        "local_endpoint": "/mcp/context",
        "status": "implemented_local_equivalent",
        "notes": "Exports ontology, action, pipeline, agent, and tool metadata as agent-consumable context.",
    },
    {
        "id": "document_intelligence",
        "display_name": "AIP Document Intelligence",
        "public_palantir_equivalent": "Document extraction strategies deployable into transforms",
        "local_endpoint": "/aip/document-intelligence/extract",
        "status": "implemented_local_equivalent",
        "notes": "Regex/schema-based extraction for local testing; no proprietary document models.",
    },
    {
        "id": "pipeline_builder_aip",
        "display_name": "AIP in Pipeline Builder",
        "public_palantir_equivalent": "Generate, explain, regex helper, transform assist, LLM node, embeddings",
        "local_endpoint": "/aip/pipeline-builder/generate and /pipelines",
        "status": "implemented_local_equivalent",
        "notes": "Prompt-to-step suggestions plus existing deterministic pipeline runner.",
    },
    {
        "id": "automate_scheduler",
        "display_name": "Automate and Scheduler",
        "public_palantir_equivalent": "Schedule/event automations integrated with Logic and ontology actions",
        "local_endpoint": "/automations, /automations/{automation_id}/run, /scheduler/generate-cron",
        "status": "implemented_local_equivalent",
        "notes": "Object-count conditions, action approval staging, and prompt-to-cron helper.",
    },
    {
        "id": "notepad_aip",
        "display_name": "AIP in Notepad",
        "public_palantir_equivalent": "Spellcheck, shorten, modify, and translate text",
        "local_endpoint": "/aip/notepad/transform",
        "status": "implemented_local_equivalent",
        "notes": "Local deterministic text transforms suitable for tests and demos.",
    },
    {
        "id": "ontology_object_sets",
        "display_name": "Ontology Object Sets",
        "public_palantir_equivalent": "Object Sets, property filters, aggregation, and Search Around graph exploration",
        "local_endpoint": "/object-sets/search, /object-sets/aggregate, and /object-sets/search-around",
        "status": "implemented_local_equivalent",
        "notes": "Generic ontology object filtering, grouped metrics, and bounded graph traversal over links.",
    },
    {
        "id": "data_health_expectations",
        "display_name": "Data Health Expectations",
        "public_palantir_equivalent": "Dataset health checks and transform validation expectations",
        "local_endpoint": "/data-assets/{asset_id}/expectations/run",
        "status": "implemented_local_equivalent",
        "notes": "Required fields, non-null, uniqueness, allowed values, regex, range, type, and row-count checks.",
    },
    {
        "id": "ontology_validator",
        "display_name": "Ontology Integrity Validator",
        "public_palantir_equivalent": "Ontology management validation for objects, links, actions, pipelines, agents, and automation",
        "local_endpoint": "/ontology/validate",
        "status": "implemented_local_equivalent",
        "notes": "Detects broken schemas, dangling graph references, cardinality errors, invalid mutations, and bad tool references.",
    },
    {
        "id": "gis_spatial_intelligence",
        "display_name": "GIS Spatial Intelligence",
        "public_palantir_equivalent": "Geospatial object layers, map-ready feature exports, radius search, and geofence analysis",
        "local_endpoint": "/gis/spatial-query, /gis/feature-collection, and /gis/geofence/evaluate",
        "status": "implemented_local_equivalent",
        "notes": "Stores GeoJSON on ontology objects and provides deterministic spatial queries without proprietary map services.",
    },
    {
        "id": "mgrs_grid_reference",
        "display_name": "MGRS Grid Reference",
        "public_palantir_equivalent": "Military grid/geospatial coordinate support for operational map workflows",
        "local_endpoint": "/gis/mgrs/encode and /gis/mgrs/decode",
        "status": "implemented_local_equivalent",
        "notes": "Encodes WGS84 latitude/longitude to MGRS and decodes MGRS cells back to map-ready coordinates.",
    },
    {
        "id": "foundry_map_layers",
        "display_name": "Foundry-Style Map Layers",
        "public_palantir_equivalent": "Map Layer Editor, ontology object layers, saved object sets, and map templates",
        "local_endpoint": "/object-sets/saved and /gis/map-layers",
        "status": "implemented_local_equivalent",
        "notes": "Persists reusable object-set filters and renders map layer FeatureCollections with style metadata.",
    },
    {
        "id": "object_views",
        "display_name": "Object Views",
        "public_palantir_equivalent": "Object-centric profile with linked objects, metrics, and workflow context",
        "local_endpoint": "/objects/{object_type_id}/{object_id}/profile",
        "status": "implemented_local_equivalent",
        "notes": "Builds a local object profile from object properties, inbound/outbound links, linked objects, and spatial metadata.",
    },
]


def list_aip_tool_catalog() -> List[Dict[str, str]]:
    return AIP_TOOL_CATALOG


def _within(query: Any, model: Any, project_ids: Optional[Iterable[str]]) -> Any:
    """`query` kept to `project_ids`: None reads every project, and an empty set reads none."""
    if project_ids is None:
        return query
    project_ids = set(project_ids)
    return query.filter(model.project_id.in_(project_ids)) if project_ids else query.filter(model.id == "__none__")


def summarize_platform(db: Session, project_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Counts over the projects named, or every project for None. T2 of GOAL_TENANCY_2026-08-27.

    Legacy automations record their project since migration 0070, so they are counted per
    project too; before, they were counted only when every project was.
    """
    summary = {
        "object_types": _within(db.query(models.ObjectType), models.ObjectType, project_ids).count(),
        "object_instances": _within(db.query(models.ObjectInstance), models.ObjectInstance, project_ids).count(),
        "link_types": _within(db.query(models.LinkType), models.LinkType, project_ids).count(),
        "action_types": _within(db.query(models.ActionType), models.ActionType, project_ids).count(),
        "data_assets": _within(db.query(models.DataAsset), models.DataAsset, project_ids).count(),
        "pipelines": _within(db.query(models.PipelineDefinition), models.PipelineDefinition, project_ids).count(),
        "agents": _within(db.query(models.AgentDefinition), models.AgentDefinition, project_ids).count(),
        "saved_object_sets": _within(db.query(models.SavedObjectSet), models.SavedObjectSet, project_ids).count(),
        "map_layers": _within(db.query(models.MapLayerDefinition), models.MapLayerDefinition, project_ids).count(),
        "logic_functions": _within(db.query(models.LogicFunction), models.LogicFunction, project_ids).count(),
        "eval_suites": _within(db.query(models.EvalSuite), models.EvalSuite, project_ids).count(),
        "tools": len(AIP_TOOL_CATALOG),
    }
    summary["automations"] = _within(db.query(models.AutomationDefinition), models.AutomationDefinition,
                                     project_ids).count()
    return summary


def build_mcp_context(db: Session, project_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """The ontology and its tooling as one export, over `project_ids` (None: every project)."""
    return {
        "tools": AIP_TOOL_CATALOG,
        "ontology": {
            "object_types": [
                {
                    "id": item.id,
                    "display_name": item.display_name,
                    "properties": item.properties,
                }
                for item in _within(db.query(models.ObjectType), models.ObjectType, project_ids).all()
            ],
            "link_types": [
                {
                    "id": item.id,
                    "display_name": item.display_name,
                    "source_object_type_id": item.source_object_type_id,
                    "target_object_type_id": item.target_object_type_id,
                    "cardinality": item.cardinality,
                }
                for item in _within(db.query(models.LinkType), models.LinkType, project_ids).all()
            ],
            "action_types": [
                {
                    "id": item.id,
                    "display_name": item.display_name,
                    "parameters": item.parameters,
                    "rules": item.rules,
                }
                for item in _within(db.query(models.ActionType), models.ActionType, project_ids).all()
            ],
        },
        "pipelines": [
            {
                "id": item.id,
                "display_name": item.display_name,
                "input_asset_id": item.input_asset_id,
                "output_asset_id": item.output_asset_id,
                "steps": item.steps,
            }
            for item in _within(db.query(models.PipelineDefinition), models.PipelineDefinition, project_ids).all()
        ],
        "agents": [
            {
                "id": item.id,
                "display_name": item.display_name,
                "allowed_object_types": item.allowed_object_types,
                "allowed_actions": item.allowed_actions,
            }
            for item in _within(db.query(models.AgentDefinition), models.AgentDefinition, project_ids).all()
        ],
        "saved_object_sets": [
            {
                "id": item.id,
                "display_name": item.display_name,
                "object_type_id": item.object_type_id,
                "filters": item.filters,
            }
            for item in _within(db.query(models.SavedObjectSet), models.SavedObjectSet, project_ids).all()
        ],
        "map_layers": [
            {
                "id": item.id,
                "display_name": item.display_name,
                "object_type_id": item.object_type_id,
                "saved_object_set_id": item.saved_object_set_id,
                "geometry_field": item.geometry_field,
                "style": item.style,
            }
            for item in _within(db.query(models.MapLayerDefinition), models.MapLayerDefinition, project_ids).all()
        ],
        "summary": summarize_platform(db, project_ids),
    }


def answer_assist_query(
    db: Session,
    *,
    prompt: str,
    application_context: Optional[str] = None,
    include_mcp_context: bool = True,
    project_ids: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    normalized = prompt.lower()
    matched_tools = [
        tool for tool in AIP_TOOL_CATALOG
        if tool["id"].replace("_", " ") in normalized
        or tool["display_name"].lower() in normalized
        or any(word in normalized for word in tool["display_name"].lower().split())
    ]

    if not matched_tools and application_context:
        context_text = application_context.lower()
        matched_tools = [
            tool for tool in AIP_TOOL_CATALOG
            if tool["id"].split("_")[0] in context_text or tool["display_name"].lower() in context_text
        ]

    if not matched_tools:
        matched_tools = AIP_TOOL_CATALOG[:4]

    summary = summarize_platform(db, project_ids) if include_mcp_context else {}
    tool_names = ", ".join(tool["display_name"] for tool in matched_tools[:5])
    answer = (
        f"Relevant local AIP tools: {tool_names}. "
        "Use the listed endpoints to inspect ontology context, build pipelines, run logic, stage actions, "
        "and evaluate agent behavior. This helper uses local metadata and does not call external LLMs."
    )

    return {
        "answer": answer,
        "referenced_tools": [tool["id"] for tool in matched_tools],
        "suggested_endpoints": [tool["local_endpoint"] for tool in matched_tools],
        "context_summary": summary,
    }


def suggest_pipeline_from_prompt(prompt: str, sample_fields: Optional[List[str]] = None) -> Dict[str, Any]:
    sample_fields = sample_fields or []
    normalized = prompt.lower()
    steps: List[Dict[str, Any]] = []
    rationale: List[str] = []

    if "open" in normalized or "filter" in normalized:
        field = "status" if "status" in sample_fields or not sample_fields else sample_fields[0]
        steps.append({"operation": "filter", "field": field, "equals": "OPEN"})
        rationale.append("Added a filter step because the prompt references filtering or open work.")

    if "clean" in normalized or "normalize" in normalized or "trim" in normalized:
        fields = [field for field in sample_fields if field not in {"id", "status"}] or sample_fields
        steps.append({"operation": "normalize", "fields": fields})
        rationale.append("Added normalization to trim and collapse whitespace in text fields.")

    if "classify" in normalized or "priority" in normalized or "sentiment" in normalized:
        field = "description" if "description" in sample_fields else (sample_fields[0] if sample_fields else "text")
        steps.append({
            "operation": "classify",
            "field": field,
            "target_field": "classification",
            "labels": {"high": ["urgent", "critical", "production"], "low": ["archive", "minor"]},
            "default": "normal",
        })
        rationale.append("Added a keyword classifier as a local deterministic equivalent to an LLM classification node.")

    if "summary" in normalized or "summarize" in normalized:
        field = "description" if "description" in sample_fields else (sample_fields[0] if sample_fields else "text")
        steps.append({"operation": "summarize", "field": field, "target_field": "summary", "max_chars": 160})
        rationale.append("Added summarization using bounded local text truncation.")

    if "ontology" in normalized or "hydrate" in normalized or "object" in normalized:
        object_id_field = "id" if "id" in sample_fields else None
        steps.append({
            "operation": "map_to_ontology",
            "object_type_id": "replace_with_object_type",
            "object_id_field": object_id_field,
            "property_map": {field: f"${field}" for field in sample_fields},
        })
        rationale.append("Added ontology hydration; replace the object type and property map with your domain schema.")

    if not steps:
        steps = [{"operation": "project", "fields": sample_fields}]
        rationale.append("No specific transform intent was detected, so a projection step was suggested.")

    slug = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")[:48] or "generated_pipeline"
    return {
        "suggested_name": slug,
        "suggested_description": f"Generated pipeline plan from prompt: {prompt[:160]}",
        "steps": steps,
        "rationale": rationale,
    }


def extract_document_intelligence(text: str, extraction_schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    extraction_schema = extraction_schema or {}
    fields: Dict[str, Any] = {}

    for field, definition in extraction_schema.items():
        pattern = definition.get("pattern") if isinstance(definition, dict) else None
        if pattern:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            fields[field] = match.group(1) if match and match.groups() else (match.group(0) if match else None)

    key_value_pattern = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _-]{1,40})\s*[:=]\s*(.+?)\s*$", re.MULTILINE)
    for key, value in key_value_pattern.findall(text):
        fields.setdefault(key.strip().lower().replace(" ", "_"), value.strip())

    entities = {
        "emails": sorted(set(re.findall(r"[\w.\-+]+@[\w.\-]+\.\w+", text))),
        "dates": sorted(set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b", text))),
        "money": sorted(set(re.findall(r"\$\s?\d+(?:,\d{3})*(?:\.\d{2})?", text))),
        "ids": sorted(set(re.findall(r"\b[A-Z]{2,}[-_]\d+\b", text))),
    }
    compact_text = re.sub(r"\s+", " ", text).strip()
    summary = compact_text[:240] + ("..." if len(compact_text) > 240 else "")
    populated = sum(1 for value in fields.values() if value)
    confidence = 0.45 + min(0.45, 0.05 * populated + 0.03 * sum(len(values) for values in entities.values()))

    return {
        "fields": fields,
        "entities": entities,
        "summary": summary,
        "confidence": round(confidence, 2),
    }


def transform_notepad_text(
    *,
    text: str,
    operation: str,
    instruction: Optional[str] = None,
    target_language: Optional[str] = None,
) -> Dict[str, str]:
    normalized = operation.lower()
    output = text
    notes = "Applied local deterministic transform."

    if normalized == "shorten":
        sentences = re.split(r"(?<=[.!?])\s+", text.strip())
        output = " ".join(sentences[:2])[:280]
    elif normalized == "spellcheck":
        replacements = {"teh": "the", "recieve": "receive", "adress": "address", "occurence": "occurrence"}
        output = text
        for wrong, right in replacements.items():
            output = re.sub(rf"\b{wrong}\b", right, output, flags=re.IGNORECASE)
    elif normalized == "modify":
        prefix = f"{instruction.strip()}: " if instruction else ""
        output = f"{prefix}{text.strip()}"
    elif normalized == "translate":
        language = target_language or "requested language"
        output = text
        notes = f"Translation requested for {language}; local runtime records intent but does not call a translation model."
    else:
        notes = f"Unknown operation '{operation}', returned input unchanged."

    return {"operation": operation, "text": output, "notes": notes}


def generate_cron_from_prompt(prompt: str) -> Dict[str, str]:
    normalized = prompt.lower()
    cron = "0 9 * * *"
    explanation = "Defaulted to every day at 09:00 UTC."

    if "hour" in normalized:
        cron = "0 * * * *"
        explanation = "Runs at the start of every hour."
    elif "weekday" in normalized or "business day" in normalized:
        cron = "0 9 * * 1-5"
        explanation = "Runs at 09:00 UTC Monday through Friday."
    elif "weekly" in normalized or "monday" in normalized:
        cron = "0 9 * * 1"
        explanation = "Runs every Monday at 09:00 UTC."
    elif "monthly" in normalized:
        cron = "0 9 1 * *"
        explanation = "Runs on the first day of each month at 09:00 UTC."
    elif "midnight" in normalized:
        cron = "0 0 * * *"
        explanation = "Runs every day at midnight UTC."

    return {"cron": cron, "timezone": "UTC", "explanation": explanation}


def _logic_cmp(op: str, left: Any, right: Any) -> bool:
    """Comparison operators for AIP Logic conditional/condition evaluation."""
    try:
        if op in ("eq", "=="):
            return left == right
        if op in ("ne", "!="):
            return left != right
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        if op == "lte":
            return left <= right
        if op == "in":
            return left in (right or [])
        if op == "contains":
            return str(right) in str(left)
        if op == "not_null":
            return left is not None
        if op == "truthy":
            return bool(left)
    except TypeError:
        return False
    return False


def _project_condition(project_id: Any) -> List[Any]:
    """No condition for None, one project for a string, any of them for a tuple, list or set."""
    if project_id is None:
        return []
    if isinstance(project_id, (tuple, list, set, frozenset)):
        return [models.ObjectInstance.project_id.in_(sorted(project_id))]
    return [models.ObjectInstance.project_id == project_id]


def _logic_object_query(db: Session, object_type_id: str, filters: Dict[str, Any], project_id: Any = None):
    """The object-set query with every filter SQL can express, and whether that was all of them."""
    query = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.object_type_id == object_type_id,
        *_project_condition(project_id),
        # A retired object (gone from its file source or materialization) is not current
        # state: agents, Logic and the tools that read through here do not see it.
        models.ObjectInstance.is_active.is_(True),
    )
    normalized = [{"field": key, "op": "equals", "value": value} for key, value in filters.items()]
    conditions, exact = _pushdown_conditions(db, normalized)
    for condition in conditions:
        query = query.filter(condition)
    return query, exact or not filters


def _logic_object_stream(db: Session, object_type_id: str, filters: Dict[str, Any], project_id: Any = None):
    """Every row `_logic_object_rows` would match, read in batches instead of held as one list.

    For a caller that folds the rows into a count, a table or a few values: the rows are
    column tuples, so neither the session nor the caller keeps more than a batch.
    """
    filters = filters or {}
    query, exact = _logic_object_query(db, object_type_id, filters, project_id)
    source = (query.with_entities(*_OBJECT_COLUMNS)
              .execution_options(stream_results=True)
              .yield_per(_STREAM_BATCH))
    for row in source:
        if exact or all((row.properties or {}).get(key) == value for key, value in filters.items()):
            yield row


def _logic_object_rows(db: Session, object_type_id: str, filters: Dict[str, Any], limit: int = 1000,
                       project_id: Any = None):
    """Query an object set with simple equality filters (AIP Logic 'Query Objects').

    Returns ``(rows, total_matching)``.

    The `limit` argument used to be applied to the list returned by ``.all()``,
    so it never reached SQL and every one of this function's twenty-one call
    sites loaded the whole object type -- including the one asking for five
    rows. It is now a SQL ``LIMIT`` whenever the predicates can be expressed in
    SQL, and a stream that stops early otherwise.

    A caller that asks for a billion rows still gets a scan; that is the
    caller's contract, not this function's, and condition B3 of
    ``docs/GOAL_2026-08-06.md`` covers it. What changed is that asking for a
    page now costs a page.
    """
    filters = filters or {}
    bounded = max(0, int(limit))
    query, exact = _logic_object_query(db, object_type_id, filters, project_id)

    if exact:
        # count(*) rather than len(list): the total was the reason callers asked
        # for everything, and the database can produce it without shipping rows.
        total = query.count()
        rows = (query.with_entities(*_OBJECT_COLUMNS).limit(bounded).all()
                if bounded else [])
        return rows, total

    # A predicate SQL cannot express. Stream, keep the page, count the rest.
    # The comparison stays `properties.get(key) == value`, deliberately not
    # `_compare_filter`: this entry point has always matched raw top-level keys,
    # and `_record_value` would resolve a filter named `id` against the row's
    # own id instead of its properties.
    matched: List[Any] = []
    total = 0
    source = (query.with_entities(*_OBJECT_COLUMNS)
              .execution_options(stream_results=True)
              .yield_per(_STREAM_BATCH))
    for row in source:
        properties = row.properties or {}
        if not all(properties.get(key) == value for key, value in filters.items()):
            continue
        total += 1
        if len(matched) < bounded:
            matched.append(row)
    return matched, total


def _logic_refuse(mask: Any, object_type_id: Any, uses: Dict[str, Any]) -> None:
    """A block that computes over a masked property is refused, naming it; the run records FAILED. R16."""
    if mask is not None:
        mask.refuse(object_type_id, uses)


def _logic_filter_fields(filters: Any) -> List[str]:
    from . import property_masking
    return property_masking.filter_fields(filters)


def _logic_rows(mask: Any, object_type_id: Any, rows: Any) -> List[Dict[str, Any]]:
    return [{"id": i.id, "properties": i.properties if mask is None else mask.properties(object_type_id, i.properties)}
            for i in rows]


def _refuse_masked_parameters(mask: Any, action_id: str, parameters: Dict[str, Any]) -> None:
    """A masked value the run read must never be written back, or proposed, as `***`. R16."""
    if mask is None or mask.empty:
        return
    from fastapi import HTTPException  # the mask's own refusal is one, so both read the same

    from . import property_masking

    def holds(value: Any) -> bool:
        if isinstance(value, dict):
            return any(holds(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return any(holds(item) for item in value)
        return value == property_masking.MASK_VALUE

    named = sorted(key for key, value in parameters.items() if holds(value))
    if named:
        raise HTTPException(status_code=403, detail={
            "message": f"Action '{action_id}' would take a masked value; it is not run without {property_masking.SENSITIVE_PERMISSION}",
            "action_type_id": action_id,
            "parameters": named,
        })


def _eval_logic_condition(condition: Dict[str, Any], scope: Dict[str, Any], db: Session,
                          mask: Any = None, project_id: Optional[str] = None) -> bool:
    """Evaluate an AIP Logic condition against the current variable scope."""
    if not condition:
        return True
    if "object_count" in condition:
        spec = condition["object_count"]
        _logic_refuse(mask, spec.get("object_type_id"), {"filter": _logic_filter_fields(spec.get("filters", {}))})
        # Only the total is compared, so no row is fetched.
        _, count = _logic_object_rows(db, spec.get("object_type_id"), spec.get("filters", {}), limit=0,
                                      project_id=project_id)
        return _logic_cmp(condition.get("op", "gt"), count, condition.get("value", 0))
    left = resolve_value(condition.get("left"), scope)
    right = resolve_value(condition.get("right"), scope)
    return _logic_cmp(condition.get("op", "truthy"), left, right)


def _deterministic_llm(block: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """A local, deterministic stand-in for an AIP Logic 'Use LLM' block.

    No network calls. Supports echo/template/summarize/classify/extract modes so
    Logic functions can be authored and exercised exactly as documented while the
    platform stays deterministic by default.
    """
    mode = block.get("mode", "echo")
    prompt = str(resolve_value(block.get("prompt", "$prompt"), scope) or "")
    if mode == "template":
        try:
            response: Any = templating.fill(block.get("template", ""), scope)
        except Exception:
            response = block.get("template", "")
    elif mode == "summarize":
        words = prompt.split()
        max_words = int(block.get("max_words", 30))
        response = " ".join(words[:max_words]) + (" ..." if len(words) > max_words else "")
    elif mode == "classify":
        labels = block.get("labels", [])
        lowered = prompt.lower()
        response = next((lbl for lbl in labels if str(lbl).lower() in lowered), (labels[0] if labels else "unknown"))
    elif mode == "extract":
        response = extract_document_intelligence(prompt, block.get("extraction_schema", {}))
    else:  # echo
        response = prompt
    return {"mode": mode, "prompt": prompt, "response": response}


def _gateway_llm(db: Session, block: Dict[str, Any], scope: Dict[str, Any], *, logic_function: models.LogicFunction,
                 mask: Any, principal: Any) -> Dict[str, Any]:
    """A "Use LLM" block that names `provider_id` (and `model_name`): the prompt goes to that model
    gateway provider in the function's project (A1 of PLAN_AIP_ROUND_2026-12-25).

    No tools unless the block asks with `tools: true` or a list of tool names; then the ontology
    tools run as the caller, confined to the function's project. `propose_action` only stages an
    approval request. A run with no caller, or no mask (one whose outputs become edits), is refused.
    """
    from . import model_gateway, ontology_tools

    if principal is None or mask is None:
        raise ValueError("A 'Use LLM' block that names a provider runs only for a calling user")
    project_id = logic_function.project_id or "default"
    prompt = str(resolve_value(block.get("prompt", "$prompt"), scope) or "")
    requested = block.get("tools")
    if requested is True:
        # As for an agent: semantic_search only where the project has an embedding model.
        names = sorted(ontology_tools.READ_TOOLS - (
            set() if model_gateway.embedding_provider_for_project(db, project_id) else {"semantic_search"}))
    elif isinstance(requested, list):
        names = sorted(ontology_tools.TOOL_NAMES & {str(name) for name in requested})
    else:
        names = []
    provider = db.get(model_gateway.ModelGatewayProvider, str(block.get("provider_id")))
    if provider is None or provider.project_id != project_id:
        raise ValueError(f"Model gateway provider '{block.get('provider_id')}' not found")
    tool_mask = model_gateway.tool_mask(db, principal, provider, [project_id])
    # What anyone may read of the project, which the run is stored under (as `aip_agents` labels
    # an agent's run). The model may hold raw values when its tools read them unmasked, or when
    # the caller's own mask is empty and the prompt carries what earlier blocks read (F1 finding 4).
    from . import property_masking
    stored_mask = property_masking.uncleared(db, project_ids=[project_id])
    if stored_mask.empty:
        sensitive_context = "none"
    elif tool_mask.empty or getattr(mask, "empty", False):
        sensitive_context = "raw"
    else:
        sensitive_context = "masked"
    ctx = ontology_tools.ToolContext(db=db, principal=principal, mask=tool_mask, projects={project_id},
                                     origin=f"logic {logic_function.id}", allowed_tools=set(names))
    messages = []
    if block.get("system_prompt"):
        messages.append({"role": "system", "content": str(block["system_prompt"])})
    messages.append({"role": "user", "content": prompt})
    outcome = model_gateway.run_tool_loop(
        db, principal, provider_id=provider.id, project_id=project_id, model_name=block.get("model_name"),
        messages=messages, tools=ontology_tools.openai_tools(names),
        execute=lambda name, arguments: ontology_tools.execute(ctx, name, arguments),
        origin=f"logic {logic_function.id}",
        parameters={key: block[key] for key in ("temperature", "max_tokens", "top_p", "seed") if key in block},
        sensitive_context=sensitive_context,
        commit=False,  # the Logic run's route commits or rolls back the whole run
    )
    return {"mode": "provider", "prompt": prompt, "response": outcome["content"], "provider_id": outcome["provider_id"],
            "sensitive_context": sensitive_context,
            "model_name": outcome["model_name"], "gateway_run_id": outcome["run_id"], "rounds": outcome["rounds"],
            "citations": outcome["citations"],
            "tool_calls": [{"name": call["name"], "arguments": call["arguments"], "is_error": call["is_error"],
                            "citations": call["citations"]} for call in outcome["tool_calls"]],
            "proposals": [{"action_type_id": call["result"]["action_type_id"], "parameters": call["result"]["parameters"],
                           "requires_approval": True, "approval_request_id": call["result"]["approval_request_id"],
                           "proposed_by": "model"}
                          for call in outcome["tool_calls"] if call["name"] == "propose_action" and not call["is_error"]]}


def _exec_logic_block_list(
    db: Session,
    *,
    logic_function: models.LogicFunction,
    blocks: List[Dict[str, Any]],
    inputs: Dict[str, Any],
    outputs: Dict[str, Any],
    trace: List[Dict[str, Any]],
    proposed_actions: List[Dict[str, Any]],
    loop_scope: Dict[str, Any],
    depth: int = 0,
    mask: Any = None,
    principal: Any = None,
    use_models: bool = True,
) -> None:
    for index, block in enumerate(blocks or []):
        block_type = block.get("type") or block.get("operation")
        # Variable scope chains inputs + loop variables + accumulated block outputs.
        scope = {**inputs, **loop_scope, **outputs}
        result: Dict[str, Any] = {}

        if block_type == "retrieve_context":
            result = build_context_pack(
                db,
                allowed_object_types=block.get("object_types", []),
                filters=block.get("filters", {}),
                limit=int(block.get("limit", 5)),
                project_id=logic_function.project_id,
                mask=mask,
            )
            outputs[block.get("output", "context")] = result
        elif block_type == "assist":
            prompt = resolve_value(block.get("prompt", "$prompt"), scope) or scope.get("prompt", "")
            result = answer_assist_query(db, prompt=str(prompt), application_context=block.get("application_context"),
                                         project_ids={logic_function.project_id})
            outputs[block.get("output", "assist")] = result
        elif block_type == "document_extract":
            text = resolve_value(block.get("text", "$text"), scope) or ""
            result = extract_document_intelligence(str(text), block.get("extraction_schema", {}))
            outputs[block.get("output", "document")] = result
        elif block_type == "pipeline_suggest":
            prompt = resolve_value(block.get("prompt", "$prompt"), scope) or scope.get("prompt", "")
            result = suggest_pipeline_from_prompt(str(prompt), block.get("sample_fields", []))
            outputs[block.get("output", "pipeline")] = result
        elif block_type == "notepad_transform":
            text = resolve_value(block.get("text", "$text"), scope) or ""
            result = transform_notepad_text(
                text=str(text),
                operation=block.get("operation_name", "shorten"),
                instruction=block.get("instruction"),
                target_language=block.get("target_language"),
            )
            outputs[block.get("output", "text")] = result
        elif block_type == "propose_action":
            action_id = block["action_type_id"]
            action = _logic_action(db, logic_function, action_id)
            parameters = {
                key: resolve_value(value, scope)
                for key, value in (block.get("parameters") or {}).items()
            }
            _refuse_masked_parameters(mask, action.id, parameters)
            proposal = {
                "action_type_id": action.id,
                "display_name": action.display_name,
                "parameters": parameters,
                "requires_approval": bool(logic_function.approval_required or (action.rules or {}).get("requires_approval")),
            }
            proposed_actions.append(proposal)
            result = proposal
            outputs[block.get("output", "proposed_action")] = proposal
        elif block_type in ("set_output", "set_variable"):
            key = block.get("key", "value")
            value = resolve_value(block.get("value"), scope)
            outputs[key] = value
            result = {key: value}
        # --- documented control flow & tool blocks ---
        elif block_type == "llm":
            if block.get("provider_id") and use_models:
                result = _gateway_llm(db, block, scope, logic_function=logic_function, mask=mask, principal=principal)
                proposed_actions.extend(result["proposals"])
            else:
                # Without use_models (eval grading unless it opts in) a block that names a
                # provider answers deterministically: no model is called, no approval is made.
                result = _deterministic_llm(block, scope)
                if block.get("provider_id"):
                    result["provider_skipped"] = block.get("provider_id")
            outputs[block.get("output", "llm")] = result
        elif block_type == "object_query":
            _logic_refuse(mask, block.get("object_type_id"), {"filter": _logic_filter_fields(block.get("filters", {}))})
            rows, count = _logic_object_rows(
                db, block.get("object_type_id"), block.get("filters", {}), int(block.get("limit", 1000)),
                project_id=logic_function.project_id,
            )
            result = {
                "object_type_id": block.get("object_type_id"),
                "count": count,
                "rows": _logic_rows(mask, block.get("object_type_id"), rows),
            }
            outputs[block.get("output", "query")] = result
        elif block_type == "object_aggregate":
            op = block.get("op", "count")
            field = block.get("field")
            # Its one number is the value, or bounds it, unless it only counts rows.
            _logic_refuse(mask, block.get("object_type_id"), {
                "filter": _logic_filter_fields(block.get("filters", {})),
                "aggregate": [field] if op in {"sum", "avg", "min", "max"} else [],
            })
            # A count is the total alone; the value ops fold the rows as they stream past.
            nums: List[Any] = []
            if op in {"sum", "avg", "min", "max"}:
                count = 0
                for row in _logic_object_stream(db, block.get("object_type_id"), block.get("filters", {}),
                                                project_id=logic_function.project_id):
                    count += 1
                    number = (row.properties or {}).get(field)
                    if isinstance(number, (int, float)) and not isinstance(number, bool):
                        nums.append(number)
            else:
                _, count = _logic_object_rows(db, block.get("object_type_id"), block.get("filters", {}), limit=0,
                                              project_id=logic_function.project_id)
            if op == "count":
                value: Any = count
            elif op == "sum":
                value = sum(nums)
            elif op == "avg":
                value = (sum(nums) / len(nums)) if nums else 0
            elif op == "min":
                value = min(nums) if nums else None
            elif op == "max":
                value = max(nums) if nums else None
            else:
                raise ValueError(f"Unsupported aggregate op '{op}'")
            result = {"op": op, "field": field, "value": value, "count": count}
            outputs[block.get("output", "aggregate")] = result
        elif block_type == "explain_object":
            from . import decision_intelligence
            object_type_id = resolve_value(block.get("object_type_id"), scope) or block.get("object_type_id")
            object_id = resolve_value(block.get("object_id"), scope) or block.get("object_id")
            if not object_type_id or not object_id:
                raise ValueError("explain_object requires object_type_id and object_id")
            result = decision_intelligence.explain_object_by_id(db, str(object_type_id), str(object_id), project_id=logic_function.project_id)
            if mask is not None:
                result = {**result, "object": mask.object(result.get("object")),
                          "duplicate_warnings": [decision_intelligence._masked_candidate(mask, warning)
                                                 for warning in result.get("duplicate_warnings") or []]}
            outputs[block.get("output", "explanation")] = result
        elif block_type == "score_risk":
            from . import decision_intelligence
            object_type_id = resolve_value(block.get("object_type_id"), scope) or block.get("object_type_id")
            object_id = resolve_value(block.get("object_id"), scope) or block.get("object_id")
            scorecard_ids = block.get("scorecard_ids") or []
            if isinstance(scorecard_ids, str):
                scorecard_ids = [item.strip() for item in scorecard_ids.split(",") if item.strip()]
            if not object_type_id or not object_id:
                raise ValueError("score_risk requires object_type_id and object_id")
            result = decision_intelligence.score_object_by_id(db, str(object_type_id), str(object_id), scorecard_ids=scorecard_ids, project_id=logic_function.project_id)
            outputs[block.get("output", "risk")] = result
        elif block_type == "run_scenario":
            from . import decision_intelligence
            seed_object_ids = resolve_value(block.get("seed_object_ids"), scope) or block.get("seed_object_ids") or []
            if isinstance(seed_object_ids, str):
                seed_object_ids = [item.strip() for item in seed_object_ids.split(",") if item.strip()]
            overrides = block.get("overrides") or {}
            propagation_rules = block.get("propagation_rules") or []
            result = decision_intelligence.run_scenario_inline(
                db,
                seed_object_ids=seed_object_ids,
                overrides=overrides,
                propagation_rules=propagation_rules,
                project_id=logic_function.project_id,
            )
            if mask is not None:
                result = decision_intelligence._masked_scenario(mask, result)
            outputs[block.get("output", "scenario")] = result
        elif block_type == "create_incident":
            from . import ops_control
            linked_objects = block.get("linked_objects") or []
            if isinstance(linked_objects, str):
                linked_objects = resolve_value(linked_objects, scope) or []
            incident = ops_control.create_incident_inline(
                db,
                display_name=str(resolve_value(block.get("display_name"), scope) or block.get("display_name") or "Logic Incident"),
                description=resolve_value(block.get("description"), scope) or block.get("description"),
                severity=str(resolve_value(block.get("severity"), scope) or block.get("severity") or "medium"),
                owner=resolve_value(block.get("owner"), scope) or block.get("owner"),
                linked_objects=linked_objects,
                alert_ids=block.get("alert_ids") or [],
                approval_ids=block.get("approval_ids") or [],
                actor=block.get("actor", "logic"),
                project_id=logic_function.project_id,
            )
            result = ops_control._incident_dict(incident)
            outputs[block.get("output", "incident")] = result
        elif block_type == "evaluate_alert_rules":
            from . import ops_control
            # Only this function's project's events: unscoped, a logic run evaluated and
            # raised alerts over every project's events.
            result = ops_control.evaluate_alert_rules_inline(
                db,
                project_id=logic_function.project_id or "default",
                limit=int(block.get("limit", 500)),
                source=block.get("source"),
                event_type=block.get("event_type"),
                status=block.get("status"),
            )
            outputs[block.get("output", "alerts")] = result
        elif block_type == "run_runbook":
            from . import ops_control
            runbook_id = resolve_value(block.get("runbook_id"), scope) or block.get("runbook_id")
            if not runbook_id:
                raise ValueError("run_runbook requires runbook_id")
            inputs = {
                key: resolve_value(value, scope)
                for key, value in (block.get("inputs") or {}).items()
            }
            incident_id = resolve_value(block.get("incident_id"), scope) or block.get("incident_id")
            result = ops_control.execute_runbook_inline(
                db,
                runbook_id=str(runbook_id),
                incident_id=incident_id,
                inputs=inputs,
                actor=block.get("actor", "logic"),
                # A runbook in another project reads as missing to this function.
                project_id=logic_function.project_id or "default",
            )
            outputs[block.get("output", "runbook")] = result
        elif block_type == "run_data_contract":
            from . import reliability_ops
            contract_id = resolve_value(block.get("contract_id"), scope) or block.get("contract_id")
            asset_id = resolve_value(block.get("asset_id"), scope) or block.get("asset_id")
            if not contract_id:
                raise ValueError("run_data_contract requires contract_id")
            result = reliability_ops.run_data_contract_inline(db, contract_id=str(contract_id), asset_id=asset_id,
                                                              project_id=logic_function.project_id)
            outputs[block.get("output", "data_contract")] = result
        elif block_type == "analyze_lineage_impact":
            from . import reliability_ops
            resource_kind = resolve_value(block.get("resource_kind"), scope) or block.get("resource_kind") or "dataset"
            resource_id = resolve_value(block.get("resource_id"), scope) or block.get("resource_id")
            if not resource_id:
                raise ValueError("analyze_lineage_impact requires resource_id")
            result = reliability_ops.analyze_lineage_impact_inline(
                db,
                resource_kind=str(resource_kind),
                resource_id=str(resource_id),
                direction=block.get("direction", "downstream"),
                max_depth=int(block.get("max_depth", 8)),
                project_id=logic_function.project_id,
            )
            outputs[block.get("output", "lineage_impact")] = result
        elif block_type == "apply_action":
            action_id = block["action_type_id"]
            action = _logic_action(db, logic_function, action_id)
            parameters = {
                key: resolve_value(value, scope)
                for key, value in (block.get("parameters") or {}).items()
            }
            _refuse_masked_parameters(mask, action.id, parameters)
            # The approval gate `POST /actions/execute` enforces for the identical call. This
            # block applied any action outright, so a logic run was a way to take a high-risk
            # action without the approval an interactive caller needs -- and `approve` is a
            # permission the role model withholds from the operators who may run logic (R15
            # of GOAL_REPAIR_2026-08-23). A gated action becomes a proposal: the run reads
            # ACTION_PROPOSED and the change goes through `/actions/execute`, where the
            # approval is staged. The function's own `approval_required` is not the test: it
            # defaults to true and describes proposals, where the action's rules are what
            # `/actions/execute` asks.
            if action_requires_approval(action):
                proposal = {
                    "action_type_id": action.id,
                    "display_name": action.display_name,
                    "parameters": parameters,
                    "requires_approval": True,
                }
                proposed_actions.append(proposal)
                result = {"action_type_id": action.id, "mutated_object_ids": [],
                          "status": "approval_required", "proposal": proposal}
            else:
                mutated = apply_action_mutations(
                    db, action_type=action, parameters=parameters, actor=block.get("actor", "logic")
                )
                result = {"action_type_id": action.id, "mutated_object_ids": mutated}
            outputs[block.get("output", "applied_action")] = result
        elif block_type == "conditional":
            condition_met = _eval_logic_condition(block.get("condition", {}), scope, db, mask, logic_function.project_id)
            branch = block.get("then", []) if condition_met else block.get("else", [])
            _exec_logic_block_list(
                db, logic_function=logic_function, blocks=branch, inputs=inputs, outputs=outputs,
                trace=trace, proposed_actions=proposed_actions, loop_scope=loop_scope, depth=depth + 1, mask=mask, principal=principal,
                use_models=use_models,
            )
            result = {"condition": condition_met, "branch": "then" if condition_met else "else"}
        elif block_type == "for_each":
            items = resolve_value(block.get("items"), scope)
            if items is None and block.get("object_type_id"):
                _logic_refuse(mask, block.get("object_type_id"), {"filter": _logic_filter_fields(block.get("filters", {}))})
                rows, _ = _logic_object_rows(db, block.get("object_type_id"), block.get("filters", {}), int(block.get("limit", 1000)),
                                             project_id=logic_function.project_id)
                items = _logic_rows(mask, block.get("object_type_id"), rows)
            item_var = block.get("item_var", "item")
            iterations = 0
            for idx, item in enumerate(items or []):
                nested_loop_scope = {**loop_scope, item_var: item, "loop_index": idx}
                _exec_logic_block_list(
                    db, logic_function=logic_function, blocks=block.get("blocks", []), inputs=inputs,
                    outputs=outputs, trace=trace, proposed_actions=proposed_actions,
                    loop_scope=nested_loop_scope, depth=depth + 1, mask=mask, principal=principal,
                    use_models=use_models,
                )
                iterations += 1
            result = {"iterations": iterations, "item_var": item_var}
        else:
            raise ValueError(f"Unsupported logic block '{block_type}'")

        trace.append({"index": index, "depth": depth, "type": block_type, "result": result})


def action_requires_approval(action: models.ActionType) -> bool:
    """The approval test `POST /actions/execute` applies, and automate and slate copy."""
    rules = action.rules or {}
    return bool(
        rules.get("requires_approval")
        or rules.get("approval_required")
        or str(rules.get("risk_level", "")).lower() in {"high", "critical"}
    )


def _logic_action(db: Session, logic_function: models.LogicFunction, action_id: str) -> models.ActionType:
    """An action a logic block names, from the function's own project only.

    `apply_action` applied whatever action the block named, so a function in one project
    changed another project's objects through that project's action, and `propose_action`
    put another project's action into this project's proposals. An action outside the
    function's project reads as missing, the same as an id that does not exist.
    """
    action = db.query(models.ActionType).filter(models.ActionType.id == action_id).first()
    if not action or (action.project_id or "default") != (logic_function.project_id or "default"):
        raise ValueError(f"ActionType '{action_id}' not found")
    return action


def execute_logic_blocks(
    db: Session,
    *,
    logic_function: models.LogicFunction,
    inputs: Dict[str, Any],
    mask: Any = None,
    principal: Any = None,
    use_models: bool = True,
) -> Dict[str, Any]:
    """Run a logic function's blocks.

    `use_models` False answers every "Use LLM" block deterministically, even one that names a
    gateway provider (eval grading, unless the eval opts in with `use_models`).

    `principal` is the caller, for a "Use LLM" block that names a gateway provider: the provider
    is asked as the caller, and its tools run as the caller. A run with no caller refuses such a
    block rather than ask a model on nobody's behalf.

    `mask` is the caller's `property_masking.PropertyMask` when the run's outputs go back to a
    person (R16 of GOAL_REPAIR): the blocks that read objects mask what they return and refuse
    what computes over a masked property, and an action never takes a masked value. None reads
    raw, for a caller that turns the outputs into edits (`ontology_core._run_function_backed`).
    """
    outputs: Dict[str, Any] = {}
    trace: List[Dict[str, Any]] = []
    proposed_actions: List[Dict[str, Any]] = []
    _exec_logic_block_list(
        db,
        logic_function=logic_function,
        blocks=logic_function.blocks or [],
        inputs=inputs,
        outputs=outputs,
        trace=trace,
        proposed_actions=proposed_actions,
        loop_scope={},
        mask=mask,
        principal=principal,
        use_models=use_models,
    )
    return {"outputs": outputs, "trace": trace, "proposed_actions": proposed_actions}


def _compare_count(count: int, operator: str, threshold: int) -> bool:
    if operator == ">":
        return count > threshold
    if operator == ">=":
        return count >= threshold
    if operator == "<":
        return count < threshold
    if operator == "<=":
        return count <= threshold
    if operator in {"=", "=="}:
        return count == threshold
    return False


def _legacy_automation_project_id(db: Session, automation: models.AutomationDefinition) -> str:
    # Recorded since migration 0070. Worked out below only for a row that has none yet.
    if getattr(automation, "project_id", None):
        return str(automation.project_id)
    return legacy_automation_references_project(db, automation)


def legacy_automation_references_project(db: Session, automation) -> str:
    """The one project an automation's condition and effect name; `default` when none.

    Raises ValueError when they name resources in different projects.
    """
    project_ids = set()
    condition = automation.condition or {}
    effect = automation.effect or {}
    references = [
        (models.ObjectType, condition.get("object_type_id")),
        (models.ActionType, effect.get("action_type_id")),
        (models.PipelineDefinition, effect.get("pipeline_id")),
        (models.LogicFunction, effect.get("logic_function_id")),
    ]
    for model, resource_id in references:
        if not resource_id:
            continue
        resource = db.get(model, str(resource_id))
        if resource is not None and getattr(resource, "project_id", None):
            project_ids.add(str(resource.project_id))
    if len(project_ids) > 1:
        raise ValueError(f"Automation '{automation.id}' references resources from multiple projects")
    return next(iter(project_ids), "default")


def evaluate_automation(
    db: Session,
    *,
    automation: models.AutomationDefinition,
    actor: str = "automation",
) -> Dict[str, Any]:
    condition = automation.condition or {}
    effect = automation.effect or {}
    project_id = _legacy_automation_project_id(db, automation)
    condition_result = False
    effect_result: Dict[str, Any] = {"status": "SKIPPED"}

    if not automation.enabled:
        return {"condition_result": False, "effect_result": {"status": "DISABLED"}}

    if condition.get("type") == "object_count":
        object_type_id = condition["object_type_id"]
        context = build_context_pack(
            db,
            allowed_object_types=[object_type_id],
            filters={object_type_id: condition.get("filters", {})},
            limit=100000,
            project_id=project_id,
        )
        count = len(context["packs"][0]["objects"]) if context["packs"] else 0
        condition_result = _compare_count(count, condition.get("operator", ">"), int(condition.get("threshold", 0)))
    elif condition.get("type") in {None, "always"}:
        condition_result = True

    if condition_result:
        if effect.get("type") == "request_approval":
            approval_id = str(uuid.uuid4())
            action = db.get(models.ActionType, effect["action_type_id"])
            if not action:
                raise ValueError(f"ActionType '{effect['action_type_id']}' not found")
            approval = models_action.ApprovalRequest(
                id=approval_id,
                project_id=action.project_id,
                action_type_id=effect["action_type_id"],
                requester=actor,
                parameters=effect.get("parameters", {}),
                status=models_action.ApprovalStatus.PENDING.value,
            )
            db.add(approval)
            effect_result = {"status": "APPROVAL_REQUESTED", "approval_request_id": approval_id}
        elif effect.get("type") == "emit_audit":
            effect_result = {"status": "AUDIT_EMITTED", "payload": effect.get("payload", {})}
        else:
            effect_result = {"status": "NO_EFFECT", "effect": effect}

    return {"condition_result": condition_result, "effect_result": effect_result}
